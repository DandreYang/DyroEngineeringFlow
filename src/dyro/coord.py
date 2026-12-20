"""Workspace coordination records under ``.dyro/coord/``.

One coordinator, a decision log and a quota/spend log, shared by every line of
the workspace.  Logs are append-only JSONL; corrections are ``void`` rows.
Every write holds the overlay lock and adds one ``coord`` event.

Dyro records what the caller states: who said what, in which window and who
wrote it down.  It cannot verify identity, and it cannot stop spending that
does not go through ``dyro coord spend``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .config import Config
from .errors import DyroError
from .events import (
    EventLogError,
    append_event_locked,
    overlay_lock,
    record_event_gap,
    validate_event_write,
)
from .families import _ABSOLUTE_PATH, _CREDENTIAL, _REMOTE
from .state import append_text, atomic_write_text


COORD_DIR = ".dyro/coord"
COORDINATOR_FILE = "coordinator.json"
DECISIONS_FILE = "decisions.jsonl"
MONEY_FILE = "money.jsonl"
MAX_TEXT = 2000
MAX_ADDRESS = 200
MAX_AMOUNT = Decimal("1000000000")
MAX_LOG_BYTES = 4 * 1024 * 1024
WORKSPACE_SUBJECT = "workspace"
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_REF = re.compile(r"^(dec|mon)_[1-9][0-9]{0,8}$")
# Required keys per row type; a row missing one fails closed.
DECISION_SCHEMA = {
    "ask": ("at", "question", "options", "recommend", "urgent", "lines", "by"),
    "decision": ("at", "said", "said_in", "understood", "prod", "resolves", "lines", "by"),
    "void": ("at", "ref", "reason", "by"),
}
MONEY_SCHEMA = {
    "quota": ("at", "line", "week", "amount", "given_in", "said", "by"),
    "spend": ("at", "line", "week", "purpose", "estimate", "approver", "by"),
    "settle": ("at", "ref", "line", "week", "actual", "by"),
    "void": ("at", "ref", "reason", "by"),
}


class CoordError(DyroError):
    """Stable, path-free failure of a coordination record."""


Clock = Callable[[], datetime]


def coord_dir(config: Config) -> Path:
    return config.root / COORD_DIR


def _now(clock: Clock | None, config: Config) -> datetime:
    """Current time in the workspace's ``[coord] timezone`` so every session
    puts the same moment in the same week; falls back to the local zone."""
    now = clock() if clock else datetime.now().astimezone()
    return now.astimezone(ZoneInfo(config.coord_timezone)) if config.coord_timezone else now


def _stamp(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


def week_start(day: date) -> date:
    """Weeks run Monday to Sunday in the recorder's local time."""
    return day - timedelta(days=day.weekday())


def _week(value: str | None, now: datetime) -> str:
    if not value:
        return week_start(now.date()).isoformat()
    try:
        return week_start(date.fromisoformat(value)).isoformat()
    except ValueError as exc:
        raise CoordError(f"周必须是日期 YYYY-MM-DD：{value!r}") from exc


def _text(
    value: object,
    label: str,
    *,
    required: bool = True,
    limit: int = MAX_TEXT,
    identity: bool = False,
) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        if required:
            raise CoordError(f"{label} 不能为空")
        return ""
    if len(text) > limit:
        raise CoordError(f"{label} 超过 {limit} 字")
    if _CONTROL.search(text):
        raise CoordError(f"{label} 含控制字符")
    if _CREDENTIAL.search(text):
        raise CoordError(f"{label} 疑似含凭据；Dyro 不存凭据")
    if identity and (_REMOTE.search(text) or _ABSOLUTE_PATH.search(text)):
        raise CoordError(f"{label} 不能含路径或网址")
    return text


def _who(value: object, label: str) -> str:
    return _text(value, label, limit=MAX_ADDRESS, identity=True)


def _amount(value: object, label: str) -> Decimal:
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise CoordError(f"{label} 必须是数字：{value!r}") from exc
    if not amount.is_finite() or not 0 < amount <= MAX_AMOUNT or amount != amount.quantize(Decimal("0.01")):
        raise CoordError(f"{label} 必须是不超过 {MAX_AMOUNT} 的正数，最多两位小数：{value!r}")
    return amount.quantize(Decimal("0.01"))


def _dec(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise CoordError("COORD_LOG_INVALID") from exc
    if not amount.is_finite():
        raise CoordError("COORD_LOG_INVALID")
    return amount


def _lines(config: Config, values: Iterable[str]) -> list[str]:
    from .workspace import get_line

    result: list[str] = []
    for value in values:
        line_id = value.strip()
        if line_id and line_id not in result:
            get_line(config, line_id)
            result.append(line_id)
    return result


def _read_rows(path: Path, schema: dict[str, tuple[str, ...]]) -> list[dict[str, object]]:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise CoordError("COORD_LOG_INVALID")
    if not path.exists():
        return []
    try:
        if path.stat().st_size > MAX_LOG_BYTES:
            raise CoordError("COORD_LOG_TOO_LARGE")
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise CoordError("COORD_LOG_INVALID") from exc
    if content and not content.endswith("\n"):
        raise CoordError("COORD_LOG_INVALID")
    rows: list[dict[str, object]] = []
    for raw in content.splitlines():
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CoordError("COORD_LOG_INVALID") from exc
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("id"), str)
            or any(key not in row for key in schema.get(str(row.get("type")), ("type",)))
        ):
            raise CoordError("COORD_LOG_INVALID")
        rows.append(row)
    return rows


def _next_id(rows: list[dict[str, object]], prefix: str) -> str:
    return f"{prefix}_{len(rows) + 1}"


def _commit(
    config: Config,
    write: Callable[[], dict[str, object]],
    *,
    action: str,
    subject: str,
    clock: Clock | None,
) -> dict[str, object]:
    """Run ``write`` under the overlay lock, then add one ``coord`` event.

    The coord files are the source of truth; a failed event append only marks
    the event log incomplete.
    """
    validate_event_write(kind="coord", actor="coord", subject=subject, facts={"action": action})
    with overlay_lock(config):
        record = write()
        try:
            append_event_locked(
                config,
                kind="coord",
                actor="coord",
                subject=subject,
                facts={"action": action, "ref": str(record.get("id", ""))},
                clock=clock,
            )
        except EventLogError as exc:
            record_event_gap(config, code=exc.code)
    return record


def _subject(lines: list[str]) -> str:
    return lines[0] if len(lines) == 1 else WORKSPACE_SUBJECT


# Coordinator -----------------------------------------------------------------


def get_coordinator(config: Config) -> dict[str, object] | None:
    path = coord_dir(config) / COORDINATOR_FILE
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CoordError("COORDINATOR_INVALID") from exc
    if not isinstance(record, dict) or not isinstance(record.get("name"), str):
        raise CoordError("COORDINATOR_INVALID")
    return record


def set_coordinator(
    config: Config,
    *,
    name: str,
    by: str,
    address: str = "",
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    name = _who(name, "协调人名字")
    address = _text(address, "地址", required=False, limit=MAX_ADDRESS)
    by = _who(by, "登记人")
    previous = get_coordinator(config)
    record: dict[str, object] = {
        "id": "coordinator",
        "name": name,
        "address": address,
        "since": _stamp(_now(clock, config)),
        "set_by": by,
        "previous": str(previous["name"]) if previous else "",
    }
    if dry_run:
        return {**record, "dry_run": True}

    def write() -> dict[str, object]:
        coord_dir(config).mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            coord_dir(config) / COORDINATOR_FILE,
            json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        )
        return record

    return _commit(config, write, action="set", subject=WORKSPACE_SUBJECT, clock=clock)


# Decisions -------------------------------------------------------------------


def _append_decision_row(
    config: Config,
    build: Callable[[list[dict[str, object]]], dict[str, object]],
    *,
    action: str,
    subject: str,
    clock: Clock | None,
) -> dict[str, object]:
    def write() -> dict[str, object]:
        path = coord_dir(config) / DECISIONS_FILE
        rows = _read_rows(path, DECISION_SCHEMA)
        record = build(rows)
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(path, json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    return _commit(config, write, action=action, subject=subject, clock=clock)


def record_ask(
    config: Config,
    *,
    question: str,
    by: str,
    lines: Iterable[str] = (),
    options: Iterable[str] = (),
    recommend: str = "",
    urgent: bool = False,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Queue a question for the user.  Non-urgent asks wait for the next brief."""
    line_ids = _lines(config, lines)
    fields: dict[str, object] = {
        "type": "ask",
        "question": _text(question, "问题"),
        "options": [_text(item, "选项", limit=200) for item in options if item.strip()],
        "recommend": _text(recommend, "推荐", required=False, limit=200),
        "urgent": bool(urgent),
        "lines": line_ids,
        "by": _who(by, "登记人"),
    }
    now = _now(clock, config)
    if dry_run:
        return {"id": "dec_0", "at": _stamp(now), **fields, "dry_run": True}
    return _append_decision_row(
        config,
        lambda rows: {"id": _next_id(rows, "dec"), "at": _stamp(now), **fields},
        action="ask",
        subject=_subject(line_ids),
        clock=clock,
    )


def record_decision(
    config: Config,
    *,
    said: str,
    said_in: str,
    understood: str,
    by: str,
    lines: Iterable[str] = (),
    prod: bool = False,
    resolves: str = "",
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Record a user's ruling: verbatim words and the recorder's reading, apart.

    ``prod`` marks a production approval.  It needs the same three facts; Dyro
    does not prove the words came from the user.
    """
    line_ids = _lines(config, lines)
    fields: dict[str, object] = {
        "type": "decision",
        "said": _text(said, "用户原话"),
        "said_in": _who(said_in, "用户说话的窗口"),
        "understood": _text(understood, "记录人的理解"),
        "prod": bool(prod),
        "resolves": resolves.strip(),
        "lines": line_ids,
        "by": _who(by, "登记人"),
    }
    now = _now(clock, config)

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        if fields["resolves"]:
            view = {item["id"]: item for item in _decision_view(rows)}
            target = view.get(str(fields["resolves"]))
            if target is None or target["type"] != "ask":
                raise CoordError(f"找不到待定事项：{fields['resolves']}")
            if target["status"] != "open":
                raise CoordError(f"待定事项已结束：{fields['resolves']}")
        return {"id": _next_id(rows, "dec"), "at": _stamp(now), **fields}

    if dry_run:
        build(_read_rows(coord_dir(config) / DECISIONS_FILE, DECISION_SCHEMA))
        return {"id": "dec_0", "at": _stamp(now), **fields, "dry_run": True}
    return _append_decision_row(
        config, build, action="decide", subject=_subject(line_ids), clock=clock
    )


def _decision_view(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    voided = {str(row.get("ref")): row for row in rows if row.get("type") == "void"}
    resolved = {
        str(row.get("resolves")): str(row["id"])
        for row in rows
        if row.get("type") == "decision" and row.get("resolves") and row["id"] not in voided
    }
    view: list[dict[str, object]] = []
    for row in rows:
        if row.get("type") not in ("ask", "decision"):
            continue
        item = dict(row)
        if row["id"] in voided:
            item["status"] = "void"
            item["void_reason"] = voided[str(row["id"])].get("reason", "")
        elif row.get("type") == "ask":
            item["status"] = "resolved" if row["id"] in resolved else "open"
            item["resolved_by"] = resolved.get(str(row["id"]), "")
        else:
            item["status"] = "decided"
        view.append(item)
    return view


def list_decisions(
    config: Config,
    *,
    line: str = "",
    open_only: bool = False,
    prod_only: bool = False,
) -> list[dict[str, object]]:
    items = _decision_view(_read_rows(coord_dir(config) / DECISIONS_FILE, DECISION_SCHEMA))
    if line:
        items = [item for item in items if not item.get("lines") or line in item["lines"]]
    if open_only:
        items = [item for item in items if item["status"] == "open"]
    if prod_only:
        items = [item for item in items if item.get("prod") and item["status"] == "decided"]
    return items


# Quotas and spends -----------------------------------------------------------


def _append_money_row(
    config: Config,
    build: Callable[[list[dict[str, object]]], dict[str, object]],
    *,
    action: str,
    subject: str,
    clock: Clock | None,
) -> dict[str, object]:
    def write() -> dict[str, object]:
        path = coord_dir(config) / MONEY_FILE
        rows = _read_rows(path, MONEY_SCHEMA)
        record = build(rows)
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(path, json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    return _commit(config, write, action=action, subject=subject, clock=clock)


def set_quota(
    config: Config,
    *,
    line: str,
    amount: str,
    given_in: str,
    said: str,
    by: str,
    week: str = "",
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Record the weekly quota the user gave for one line; the latest one counts."""
    (line_id,) = _lines(config, [line]) or [""]
    if not line_id:
        raise CoordError("必须指定开发线")
    now = _now(clock, config)
    fields: dict[str, object] = {
        "type": "quota",
        "line": line_id,
        "week": _week(week, now),
        "amount": str(_amount(amount, "额度")),
        "given_in": _who(given_in, "用户给额度的窗口"),
        "said": _text(said, "用户原话"),
        "by": _who(by, "登记人"),
    }
    if dry_run:
        return {"id": "mon_0", "at": _stamp(now), **fields, "dry_run": True}
    return _append_money_row(
        config,
        lambda rows: {"id": _next_id(rows, "mon"), "at": _stamp(now), **fields},
        action="quota",
        subject=line_id,
        clock=clock,
    )


def _money_balance(rows: list[dict[str, object]], line: str, week: str) -> dict[str, object]:
    voided = {str(row.get("ref")) for row in rows if row.get("type") == "void"}
    settled = {
        str(row.get("ref")): _dec(row["actual"])
        for row in rows
        if row.get("type") == "settle" and row["id"] not in voided
    }
    quota: Decimal | None = None
    spends: list[dict[str, object]] = []
    spent = Decimal("0.00")
    for row in rows:
        if row["id"] in voided or row.get("line") != line or row.get("week") != week:
            continue
        if row.get("type") == "quota":
            quota = _dec(row["amount"])
        elif row.get("type") == "spend":
            actual = settled.get(str(row["id"]))
            counted = actual if actual is not None else _dec(row["estimate"])
            spent += counted
            spends.append({**row, "actual": str(actual) if actual is not None else "", "counted": str(counted)})
    return {
        "line": line,
        "week": week,
        "quota": str(quota) if quota is not None else "",
        "spent": str(spent),
        "remaining": str(quota - spent) if quota is not None else "",
        "spends": spends,
    }


def check_spend(quota: str, remaining: str, estimate: Decimal) -> str:
    """Return why a new spend must be refused, or "" when it fits the quota.

    A spend counts at its estimate until it is settled, then at its actual.
    """
    if not quota:
        return "本周没有用户给的额度；请先找用户给额度"
    if estimate > Decimal(remaining):
        return f"超出本周额度：余额 {remaining}，本笔预估 {estimate}；请找用户"
    return ""


def balance(
    config: Config, *, line: str, week: str = "", clock: Clock | None = None
) -> dict[str, object]:
    return _money_balance(
        _read_rows(coord_dir(config) / MONEY_FILE, MONEY_SCHEMA), line, _week(week, _now(clock, config))
    )


def record_spend(
    config: Config,
    *,
    line: str,
    purpose: str,
    estimate: str,
    approver: str,
    by: str,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Record one paid action against this week's quota, or refuse it."""
    (line_id,) = _lines(config, [line]) or [""]
    if not line_id:
        raise CoordError("必须指定开发线")
    now = _now(clock, config)
    cost = _amount(estimate, "预估金额")
    fields: dict[str, object] = {
        "type": "spend",
        "line": line_id,
        "week": _week("", now),
        "purpose": _text(purpose, "用途"),
        "estimate": str(cost),
        "approver": _who(approver, "批准人"),
        "by": _who(by, "登记人"),
    }

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        current = _money_balance(rows, line_id, str(fields["week"]))
        refusal = check_spend(str(current["quota"]), str(current["remaining"]), cost)
        if refusal:
            raise CoordError(refusal)
        return {"id": _next_id(rows, "mon"), "at": _stamp(now), **fields}

    if dry_run:
        build(_read_rows(coord_dir(config) / MONEY_FILE, MONEY_SCHEMA))
        return {"id": "mon_0", "at": _stamp(now), **fields, "dry_run": True}
    return _append_money_row(config, build, action="spend", subject=line_id, clock=clock)


def settle_spend(
    config: Config,
    ref: str,
    *,
    actual: str,
    by: str,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Record the actual cost.  It may exceed the quota: the money is spent."""
    cost = _amount(actual, "实际金额")
    by = _who(by, "登记人")
    now = _now(clock, config)

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        target = next((row for row in rows if row["id"] == ref), None)
        if target is None or target.get("type") != "spend":
            raise CoordError(f"找不到花费记录：{ref}")
        if any(row.get("type") == "void" and row.get("ref") == ref for row in rows):
            raise CoordError(f"花费记录已作废：{ref}")
        return {
            "id": _next_id(rows, "mon"),
            "at": _stamp(now),
            "type": "settle",
            "ref": ref,
            "line": target["line"],
            "week": target["week"],
            "actual": str(cost),
            "by": by,
        }

    if dry_run:
        return {**build(_read_rows(coord_dir(config) / MONEY_FILE, MONEY_SCHEMA)), "id": "mon_0", "dry_run": True}
    return _append_money_row(config, build, action="settle", subject=WORKSPACE_SUBJECT, clock=clock)


def void_entry(
    config: Config,
    ref: str,
    *,
    reason: str,
    by: str,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Void one decision or money row.  Nothing is deleted."""
    if not _REF.fullmatch(ref):
        raise CoordError(f"记录编号无效：{ref}")
    reason = _text(reason, "作废原因")
    by = _who(by, "登记人")
    filename = DECISIONS_FILE if ref.startswith("dec_") else MONEY_FILE
    prefix = ref.split("_", 1)[0]
    now = _now(clock, config)

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        target = next((row for row in rows if row["id"] == ref), None)
        if target is None or target.get("type") == "void":
            raise CoordError(f"找不到记录：{ref}")
        if any(row.get("type") == "void" and row.get("ref") == ref for row in rows):
            raise CoordError(f"记录已作废：{ref}")
        return {
            "id": _next_id(rows, prefix),
            "at": _stamp(now),
            "type": "void",
            "ref": ref,
            "reason": reason,
            "by": by,
        }

    if dry_run:
        schema = DECISION_SCHEMA if prefix == "dec" else MONEY_SCHEMA
        return {**build(_read_rows(coord_dir(config) / filename, schema)), "id": f"{prefix}_0", "dry_run": True}
    append = _append_decision_row if prefix == "dec" else _append_money_row
    return append(config, build, action="void", subject=WORKSPACE_SUBJECT, clock=clock)


# Read views ------------------------------------------------------------------


def line_view(config: Config, line: str, *, clock: Clock | None = None) -> dict[str, object]:
    """What a line reads before it starts work."""
    (line_id,) = _lines(config, [line]) or [""]
    if not line_id:
        raise CoordError("必须指定开发线")
    items = list_decisions(config, line=line_id)
    decided = [item for item in items if item["status"] == "decided"]
    return {
        "line": line_id,
        "coordinator": get_coordinator(config),
        "open_asks": [item for item in items if item["status"] == "open"],
        "recent_decisions": decided[-10:],
        "balance": balance(config, line=line_id, clock=clock),
        "environments": _environments(config, clock),
    }


def _environments(config: Config, clock: Clock | None) -> list[dict[str, object]]:
    from .env import env_status

    return env_status(config, clock=clock) if config.environments else []


def brief(
    config: Config, *, since_hours: int = 12, clock: Clock | None = None
) -> dict[str, object]:
    """Facts for a periodic summary.  The coordinator writes the prose."""
    if since_hours < 1:
        raise CoordError("since_hours 必须是正整数")
    now = _now(clock, config)
    since = now - timedelta(hours=since_hours)

    def recent(row: dict[str, object], key: str) -> bool:
        try:
            stamp = datetime.fromisoformat(str(row.get(key, "")))
        except ValueError:
            return False
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp >= since

    decisions = _decision_view(_read_rows(coord_dir(config) / DECISIONS_FILE, DECISION_SCHEMA))
    money_rows = _read_rows(coord_dir(config) / MONEY_FILE, MONEY_SCHEMA)
    week = _week("", now)
    spend_lines = sorted(
        {str(row["line"]) for row in money_rows if row.get("line") and row.get("week") == week}
    )
    delivery: list[dict[str, object]] = []
    if config.ledger_file.exists():
        for raw in config.ledger_file.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and recent(row, "ts"):
                delivery.append(
                    {key: row.get(key, "") for key in ("ts", "task_id", "phase", "repository")}
                )
    open_asks = [item for item in decisions if item["status"] == "open"]
    voided_money = {row.get("ref") for row in money_rows if row.get("type") == "void"}
    return {
        "since": _stamp(since),
        "until": _stamp(now),
        "coordinator": get_coordinator(config),
        "decisions": [item for item in decisions if item["type"] == "decision" and recent(item, "at")],
        "open_asks": sorted(open_asks, key=lambda item: not item.get("urgent")),
        "spends": [
            row
            for row in money_rows
            if row.get("type") in ("spend", "settle")
            and recent(row, "at")
            and not {row["id"], row.get("ref")} & voided_money
        ],
        "balances": [_money_balance(money_rows, line, week) for line in spend_lines],
        "environments": _environments(config, clock),
        "delivery": delivery,
    }
