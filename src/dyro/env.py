"""Shared-environment leases: which line holds each repository slot.

Environments are declared in ``dyro.toml`` under ``[environments.<id>]``.  A
workspace that declares none sees no change.  Leases live in
``.dyro/coord/env.jsonl`` as append-only ``claim``, ``push`` and ``release``
rows.  ``probe`` runs the configured read-back commands and writes nothing.

A released or expired slot is free to claim, but the environment still runs
what was pushed last, so the mixed-version check keeps the last holder.
Dyro only gates its own pushes; a plain ``git push`` is not stopped.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
import json
import os
import re
import signal
import subprocess
import threading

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
from .errors import DyroError
from .events import overlay_lock
from .process import git_read, require_ok
from .state import append_text


ENV_FILE = "env.jsonl"
MAX_LEASE_HOURS = 168
# ponytail: fixed; probes run remote commands, add a per-probe knob if 90s is too short.
PROBE_TIMEOUT = 90
PROBE_OUTPUT_BYTES = 64 * 1024
ENV_SCHEMA = {
    "claim": ("at", "env", "line", "repos", "until", "purpose", "by"),
    # ``repos`` stays a list so 0.7.21 clients, which require that for any
    # non-claim row, still read the log; the commits go in ``commits``.
    "push": ("at", "env", "line", "repos", "commits", "branch", "by"),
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
        if row["type"] == "push":
            valid = valid and isinstance(row["commits"], dict)
        valid = valid and isinstance(row.get("refs", {}), dict)
        try:
            if row["type"] == "claim":
                datetime.fromisoformat(str(row["until"]))
        except ValueError:
            valid = False
        if not valid:
            raise CoordError("COORD_LOG_INVALID")
    return rows


def _slots(rows: list[dict[str, object]], env_id: str) -> dict[str, dict[str, object]]:
    """Fold claims, pushes and releases.  ``claimed_commit`` is the line's
    branch tip when it claimed, or the commit of the ``ref`` it named;
    ``pushed_commit`` is what ``env push`` sent.
    What the environment actually runs is read only by ``probe``."""
    slots: dict[str, dict[str, object]] = {}
    for row in rows:
        if row.get("env") != env_id:
            continue
        if row.get("type") == "claim":
            refs = dict(row.get("refs", {}))
            for repo, commit in dict(row["repos"]).items():
                previous = slots.get(repo)
                # Renewing keeps what this line already pushed: the environment still runs it.
                # A named ref says something else runs there now.
                same_line = previous is not None and previous["line"] == row["line"]
                kept = previous if same_line and repo not in refs else {}
                slots[repo] = {
                    "line": row["line"],
                    "claimed_commit": commit,
                    "ref": refs.get(repo, ""),
                    "since": row["at"],
                    "until": row["until"],
                    "purpose": row["purpose"],
                    "config_change": row.get("config_change", ""),
                    "rollback": row.get("rollback", ""),
                    "by": row["by"],
                    "claim": row["id"],
                    "released": False,
                    "pushed_commit": kept.get("pushed_commit", ""),
                    "pushed_at": kept.get("pushed_at", ""),
                }
        elif row.get("type") == "push":
            for repo, commit in dict(row["commits"]).items():
                slot = slots.get(repo)
                if slot is not None and slot["line"] == row["line"]:
                    slot["pushed_commit"] = commit
                    slot["pushed_at"] = row["at"]
        elif row.get("type") == "release":
            for repo in row["repos"]:
                slot = slots.get(repo)
                if slot is not None and slot["line"] == row["line"]:
                    slot["released"] = True
    return slots


def _version(slot: dict[str, object]) -> str:
    """The commit the environment should run for this slot."""
    return str(slot.get("pushed_commit") or slot["claimed_commit"])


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


def _ref_commit(config: Config, line, repo: str, ref: str) -> str:
    from .workspace import line_repository_path

    path = line_repository_path(config, line, repo)
    result = git_read(path, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if result.code != 0:
        raise CoordError(f"{repo} 里找不到 {ref}；请先 fetch，远端分支写成 origin/<分支>")
    return result.stdout.strip()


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
    refs: Mapping[str, str] | None = None,
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Lease repository slots of one environment for one line.

    Refuses a slot another line still holds unless ``take_over``.  Refuses to
    leave a slot on another line's version unless ``accept_mixed``.  ``refs``
    names, per repository, the branch or commit that is really deployed when it
    is not the line's own branch.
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
    refs = {repo: _text(ref, f"{repo} 的 --ref") for repo, ref in (refs or {}).items()}
    stray = [repo for repo in refs if repo not in repos]
    if stray:
        raise CoordError(f"--ref 只能写这次登记的仓库，多了：{', '.join(stray)}")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= MAX_LEASE_HOURS:
        raise CoordError(f"租约时长必须是 1 到 {MAX_LEASE_HOURS} 小时")
    config_change = _text(config_change, "测试配置改动", required=False)
    rollback = _text(rollback, "回滚办法", required=bool(config_change))
    fields: dict[str, object] = {
        "type": "claim",
        "env": env.id,
        "line": target.id,
        "repos": {
            repo: _ref_commit(config, target, repo, refs[repo]) if repo in refs else _line_tip(config, target, repo)
            for repo in repos
        },
        "refs": refs,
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
            {"repository": repo, "line": slots[repo]["line"],
             "claimed_commit": slots[repo]["claimed_commit"], "version": _version(slots[repo])}
            for repo in env.repositories
            if repo not in repos and repo in slots and slots[repo]["line"] != target.id
        ]
        if mixed and not accept_mixed:
            detail = "；".join(
                f"{item['repository']} 最后由 {item['line']} 登记（版本 {str(item['version'])[:10]}）"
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
    from .line_ops import anchor_locks

    # Every Dyro push checks the lease while holding these anchor locks, so a
    # take-over waits for a push already past its check instead of racing it.
    with anchor_locks(config, repos):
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



def push(
    config: Config,
    env_id: str,
    *,
    line: str,
    by: str,
    repositories: Iterable[str] = (),
    clock: Clock | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Push a line's held repositories to the environment's ``push_branch``.

    The lease gate inside ``push_line`` refuses repositories the line does not
    hold.  The ``push`` row is written under the push locks, also when a later
    repository fails, so two pushes of one line cannot record out of order.
    """
    from .workspace import get_line, push_line

    env = _environment(config, env_id)
    if not env.push_branch:
        raise CoordError(f"{env.id} 没有配置 push_branch，不能用 env push")
    target = get_line(config, line)
    branch = env.push_branch.replace("{line}", target.id)
    if not any(fnmatchcase(branch, pattern) for pattern in env.triggers):
        raise CoordError(f"{branch} 不匹配 {env.id} 的触发分支，推送后不会部署")
    by = _who(by, "登记人")
    requested = list(dict.fromkeys(repo.strip() for repo in repositories if repo.strip()))
    outside = [repo for repo in requested if repo not in env.repositories]
    if outside:
        raise CoordError(f"{env.id} 不部署这些仓库：{', '.join(outside)}")
    unpushable = [
        repo for repo in requested
        if repo in target.repositories and target.storage_for(repo) != "linked-worktree"
    ]
    if unpushable:
        raise CoordError(f"这些仓库在开发线 {target.id} 里没有独立 worktree，不能推送：{', '.join(unpushable)}")
    skipped: list[str] = []
    if not requested:
        with overlay_lock(config):
            slots = _slots(_rows(config), env.id)
        now = _now(clock, config)
        held = [
            repo for repo in env.repositories
            if _state(slots.get(repo), now) == "held" and slots[repo]["line"] == target.id
        ]
        if not held:
            raise CoordError(f"{target.id} 没有持有 {env.id} 的任何仓库；先运行 dyro env claim")
        requested = [repo for repo in held if target.storage_for(repo) == "linked-worktree"]
        skipped = [repo for repo in held if repo not in requested]
        if not requested:
            raise CoordError(f"{target.id} 持有的仓库都没有独立 worktree，不能推送：{', '.join(skipped)}")

    def row(rows: list[dict[str, object]], commits: dict[str, str]) -> dict[str, object]:
        return {"id": _next_id(rows, "env"), "at": _stamp(_now(clock, config)), "type": "push",
                "env": env.id, "line": target.id, "repos": list(commits or requested),
                "commits": commits, "branch": branch, "by": by}

    if dry_run:
        push_line(config, target.id, dry_run=True, repositories=requested, branch=branch)
        return {**row(_rows(config), {}), "id": "env_0", "repos": requested, "skipped": skipped, "dry_run": True}
    written: dict[str, object] = {}

    def record(commits: dict[str, str]) -> None:
        try:
            written.update(_append(config, lambda rows: row(rows, commits), action="push", subject=target.id, clock=clock))
        except DyroError as exc:
            raise CoordError(f"已推送 {', '.join(commits)}，但登记失败：{exc}") from exc

    try:
        push_line(config, target.id, repositories=requested, branch=branch, on_pushed=record)
    except DyroError as exc:
        if not written:
            raise
        raise CoordError(f"{exc}\n已推送并登记：{', '.join(dict(written['commits']))}") from exc
    return {**written, "skipped": skipped}


def _probe_run(argv: tuple[str, ...], cwd) -> tuple[int | None, str, str]:
    """Run one probe with a hard deadline.

    The probe runs in its own process group, which is killed when it ends or
    times out, so a wrapper that leaves children behind cannot hang Dyro.
    stderr is discarded: warnings there must not be mistaken for the commit.
    """
    try:
        process = subprocess.Popen(
            argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as exc:
        return None, "", f"探测命令无法启动：{exc.strerror or type(exc).__name__}"
    chunks: list[bytes] = []

    def drain() -> None:
        total = 0
        while total < PROBE_OUTPUT_BYTES and (chunk := process.stdout.read1(4096)):
            chunks.append(chunk)
            total += len(chunk)

    reader = threading.Thread(target=drain, name="dyro-env-probe", daemon=True)
    reader.start()
    try:
        code: int | None = process.wait(timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        code = None
    finally:
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except OSError:
            pass
    # A child that left the group may keep the pipe open; the daemon reader is
    # abandoned rather than closing the pipe under it.
    reader.join(timeout=1)
    if not reader.is_alive():
        process.stdout.close()
    if code is None:
        process.wait()
        return None, "", f"探测命令超过 {PROBE_TIMEOUT} 秒"
    return code, b"".join(chunks)[:PROBE_OUTPUT_BYTES].decode("utf-8", "replace"), ""


def probe(
    config: Config,
    env_id: str,
    *,
    repositories: Iterable[str] = (),
    clock: Clock | None = None,
) -> dict[str, object]:
    """Read back what the environment runs and compare with the lease.

    Only the commit the ``commit`` pattern picks is reported; raw output may
    carry secrets and is never shown.  ``deploying`` is ``yes`` for exit code
    0, ``no`` for 1, ``unknown`` otherwise, empty when not configured.
    """
    env = _environment(config, env_id)
    requested = list(dict.fromkeys(repo.strip() for repo in repositories if repo.strip()))
    outside = [repo for repo in requested if repo not in env.repositories]
    if outside:
        raise CoordError(f"{env.id} 不部署这些仓库：{', '.join(outside)}")
    with overlay_lock(config):
        slots = _slots(_rows(config), env.id)
    now = _now(clock, config)
    deploying = ""
    if env.deploying:
        code, _, _ = _probe_run(env.deploying, config.root)
        deploying = {0: "yes", 1: "no"}.get(code, "unknown")
    items: list[dict[str, object]] = []
    for repo in requested or env.repositories:
        slot = slots.get(repo)
        item: dict[str, object] = {
            "repository": repo,
            "line": slot["line"] if slot else "",
            "lease": _state(slot, now),
            "expected": _version(slot) if slot else "",
            "deployed": "",
            "result": "no_probe",
            "reason": "",
        }
        spec = env.probes.get(repo)
        if spec is not None:
            code, output, reason = _probe_run(spec.argv, config.root)
            match = re.search(spec.commit, output) if code == 0 else None
            found = ((match.group(match.re.groups) if match else "") or "").lower()
            if code != 0:
                item.update(result="unknown", reason=reason or f"探测命令退出码 {code}")
            elif not re.fullmatch(r"[0-9a-f]{7,40}", found):
                item.update(result="unknown", reason="输出里没找到提交号")
            elif not item["expected"]:
                item.update(result="untracked", deployed=found)
            else:
                item.update(deployed=found,
                            result="match" if str(item["expected"]).startswith(found) else "mismatch")
        items.append(item)
    return {"env": env.id, "deploying": deploying, "repositories": items}
