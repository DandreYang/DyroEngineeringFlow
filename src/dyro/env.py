"""Shared-environment leases: which line holds each repository slot.

Environments are declared in ``dyro.toml`` under ``[environments.<id>]``.  A
workspace that declares none sees no change.  Leases live in
``.dyro/coord/env.jsonl`` as append-only ``claim`` and ``release`` rows.

A released or expired slot is free to claim, but the environment still runs
what was pushed last, so the mixed-version check keeps the last holder.
Dyro only gates its own pushes; a plain ``git push`` is not stopped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
import json

from .config import Config, Environment
from .coord import (
    Clock,
    CoordError,
    _commit,
    _next_id,
    _now,
    _read_rows,
    _stamp,
    _text,
    _who,
    coord_dir,
)
from .events import overlay_lock
from .process import git_read, require_ok
from .state import append_text


ENV_FILE = "env.jsonl"
MAX_LEASE_HOURS = 168
ENV_SCHEMA = {
    "claim": ("at", "env", "line", "repos", "until", "purpose", "by"),
    "release": ("at", "env", "line", "repos", "by"),
}


def _environment(config: Config, env_id: str) -> Environment:
    if not config.environments:
        raise CoordError("工作区未声明共享环境；请在 dyro.toml 添加 [environments.<id>]")
    env = config.environments.get(env_id)
    if env is None:
        raise CoordError(f"未声明的共享环境：{env_id}；已声明：{', '.join(config.environments)}")
    return env


def _rows(config: Config) -> list[dict[str, object]]:
    rows = _read_rows(coord_dir(config) / ENV_FILE, ENV_SCHEMA)
    for row in rows:
        repos = row["repos"]
        valid = isinstance(repos, dict) if row["type"] == "claim" else isinstance(repos, list)
        try:
            if row["type"] == "claim":
                datetime.fromisoformat(str(row["until"]))
        except ValueError:
            valid = False
        if not valid:
            raise CoordError("COORD_LOG_INVALID")
    return rows


def _slots(rows: list[dict[str, object]], env_id: str) -> dict[str, dict[str, object]]:
    """Fold claims and releases.  ``claimed_commit`` is the line's branch tip
    when it claimed; what the environment actually runs is not read here."""
    slots: dict[str, dict[str, object]] = {}
    for row in rows:
        if row.get("env") != env_id:
            continue
        if row.get("type") == "claim":
            for repo, commit in dict(row["repos"]).items():
                slots[repo] = {
                    "line": row["line"],
                    "claimed_commit": commit,
                    "since": row["at"],
                    "until": row["until"],
                    "purpose": row["purpose"],
                    "config_change": row.get("config_change", ""),
                    "rollback": row.get("rollback", ""),
                    "by": row["by"],
                    "claim": row["id"],
                    "released": False,
                }
        elif row.get("type") == "release":
            for repo in row["repos"]:
                slot = slots.get(repo)
                if slot is not None and slot["line"] == row["line"]:
                    slot["released"] = True
    return slots


def _state(slot: dict[str, object] | None, now: datetime) -> str:
    if slot is None:
        return "unclaimed"
    if slot["released"]:
        return "released"
    if datetime.fromisoformat(str(slot["until"])) <= now:
        return "expired"
    return "held"


def env_status(
    config: Config, env_id: str = "", *, clock: Clock | None = None
) -> list[dict[str, object]]:
    envs = [_environment(config, env_id)] if env_id else list(config.environments.values())
    rows = _rows(config)
    now = _now(clock, config)
    result: list[dict[str, object]] = []
    for env in envs:
        slots = _slots(rows, env.id)
        result.append(
            {
                "env": env.id,
                "triggers": list(env.triggers),
                "repositories": [
                    {"repository": repo, "state": _state(slots.get(repo), now), "slot": slots.get(repo)}
                    for repo in env.repositories
                ],
            }
        )
    return result


def _line_tip(config: Config, line, repo: str) -> str:
    from .workspace import line_repository_path

    path = line_repository_path(config, line, repo)
    return require_ok(
        git_read(path, "rev-parse", "--verify", f"refs/heads/{line.branch}^{{commit}}"),
        f"读取 {repo} 的 {line.branch}",
    ).stdout.strip()


def claim(
    config: Config,
    env_id: str,
    *,
    line: str,
    repositories: Iterable[str],
    hours: int,
    purpose: str,
    by: str,
    config_change: str = "",
    rollback: str = "",
    accept_mixed: bool = False,
    take_over: bool = False,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Lease repository slots of one environment for one line.

    Refuses a slot another line still holds unless ``take_over``.  Refuses to
    leave a slot on another line's version unless ``accept_mixed``.
    """
    from .workspace import get_line

    env = _environment(config, env_id)
    target = get_line(config, line)
    repos = list(dict.fromkeys(repo.strip() for repo in repositories if repo.strip()))
    if not repos:
        raise CoordError("至少指定一个仓库")
    outside = [repo for repo in repos if repo not in env.repositories]
    if outside:
        raise CoordError(f"{env.id} 不部署这些仓库：{', '.join(outside)}")
    absent = [repo for repo in repos if repo not in target.repositories]
    if absent:
        raise CoordError(f"开发线 {target.id} 不含这些仓库：{', '.join(absent)}")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_LEASE_HOURS:
        raise CoordError(f"租约时长必须是 1 到 {MAX_LEASE_HOURS} 小时")
    config_change = _text(config_change, "测试配置改动", required=False)
    rollback = _text(rollback, "回滚办法", required=bool(config_change))
    fields: dict[str, object] = {
        "type": "claim",
        "env": env.id,
        "line": target.id,
        "repos": {repo: _line_tip(config, target, repo) for repo in repos},
        "purpose": _text(purpose, "用途"),
        "config_change": config_change,
        "rollback": rollback,
        "by": _who(by, "登记人"),
    }
    now = _now(clock, config)

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        slots = _slots(rows, env.id)
        held = {
            repo: slots[repo]
            for repo in repos
            if _state(slots.get(repo), now) == "held" and slots[repo]["line"] != target.id
        }
        if held and not take_over:
            detail = "；".join(f"{repo} 由 {slot['line']} 持有至 {slot['until']}" for repo, slot in held.items())
            raise CoordError(f"{detail}。与对方确认后加 --take-over")
        mixed = [
            {"repository": repo, "line": slots[repo]["line"], "claimed_commit": slots[repo]["claimed_commit"]}
            for repo in env.repositories
            if repo not in repos and repo in slots and slots[repo]["line"] != target.id
        ]
        if mixed and not accept_mixed:
            detail = "；".join(
                f"{item['repository']} 最后由 {item['line']} 登记（版本 {str(item['claimed_commit'])[:10]}）"
                for item in mixed
            )
            raise CoordError(f"{detail}。确认这样组合能用后加 --accept-mixed")
        return {
            "id": _next_id(rows, "env"),
            "at": _stamp(now),
            **fields,
            "until": _stamp(now + timedelta(hours=hours)),
            "took_over": sorted(held),
            "mixed": mixed,
            "unclaimed": [repo for repo in env.repositories if repo not in repos and repo not in slots],
        }

    if dry_run:
        return {**build(_rows(config)), "id": "env_0", "dry_run": True}
    return _append(config, build, action="claim", subject=target.id, clock=clock)


def release(
    config: Config,
    env_id: str,
    *,
    line: str,
    by: str,
    repositories: Iterable[str] = (),
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    env = _environment(config, env_id)
    requested = [repo.strip() for repo in repositories if repo.strip()]
    by = _who(by, "登记人")
    now = _now(clock, config)

    def build(rows: list[dict[str, object]]) -> dict[str, object]:
        slots = _slots(rows, env.id)
        mine = [
            repo for repo, slot in slots.items()
            if slot["line"] == line and not slot["released"]
        ]
        repos = requested or mine
        foreign = [repo for repo in repos if repo not in mine]
        if not repos or foreign:
            raise CoordError(f"{line} 没有持有 {env.id} 的这些仓库：{', '.join(foreign) or '全部'}")
        return {"id": _next_id(rows, "env"), "at": _stamp(now), "type": "release",
                "env": env.id, "line": line, "repos": repos, "by": by}

    if dry_run:
        return {**build(_rows(config)), "id": "env_0", "dry_run": True}
    return _append(config, build, action="release", subject=line, clock=clock)


def _append(config: Config, build, *, action: str, subject: str, clock: Clock | None) -> dict[str, object]:
    def write() -> dict[str, object]:
        path = coord_dir(config) / ENV_FILE
        record = build(_read_rows(path, ENV_SCHEMA))
        path.parent.mkdir(parents=True, exist_ok=True)
        append_text(path, json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    return _commit(config, write, action=f"env_{action}", subject=subject, clock=clock)


def require_push_lease(
    config: Config,
    *,
    line_id: str,
    pushes: Mapping[str, str],
    clock: Clock | None = None,
) -> None:
    """Refuse a Dyro push that would deploy to an environment ``line_id`` does not hold.

    ``pushes`` maps repository id to the branch about to be pushed.
    """
    if not config.environments:
        return
    hits = [
        (env, repo)
        for env in config.environments.values()
        for repo, branch in pushes.items()
        if repo in env.repositories and any(fnmatchcase(branch, pattern) for pattern in env.triggers)
    ]
    if not hits:
        return
    with overlay_lock(config):
        rows = _rows(config)
    now = _now(clock, config)
    missing = [
        f"{env.id}/{repo}"
        for env, repo in hits
        if _state(slot := _slots(rows, env.id).get(repo), now) != "held" or slot["line"] != line_id
    ]
    if missing:
        raise CoordError(
            f"这次推送会触发共享环境部署，但开发线 {line_id} 没有持有：{', '.join(missing)}。"
            f"先运行 dyro env claim <环境> --line {line_id} --repos <仓库>"
        )
