"""``dyro coord`` command group: coordinator, decisions, quotas, spends, brief."""

from __future__ import annotations

import argparse

from . import coord, env


def _split(values: list[str] | None) -> list[str]:
    return [part.strip() for value in values or [] for part in value.split(",") if part.strip()]


def _write_args(parser: argparse.ArgumentParser, *, by: bool = True) -> None:
    if by:
        parser.add_argument("--by", required=True, help="登记人：写下这条记录的会话或人")
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="只校验并打印，不写入（兼容全局 --dry-run）",
    )
    parser.add_argument("--yes", action="store_true", help="确认写入")
    parser.add_argument("--format", choices=("text", "json"), default="text")


def _context(args: argparse.Namespace, label: str | None = None):
    from .cli import _config
    from .errors import DyroError

    if label and not args.yes and not args.dry_run:
        raise DyroError(f"{label}会写入协调记录；请先用 --dry-run 检查，再加 --yes 执行")
    return _config(args)


def _emit(args: argparse.Namespace, kind: str, payload: dict[str, object], text: str) -> None:
    from .cli import _print_control_plane_json

    if args.format == "json":
        _print_control_plane_json(kind, **payload)
        return
    print(("DRY RUN: " if payload.get("dry_run") else "") + text)


def _lines_text(item: dict[str, object]) -> str:
    lines = item.get("lines") or []
    return "、".join(str(line) for line in lines) if lines else "全工作区"


def _decision_text(item: dict[str, object]) -> str:
    status = {"open": "待定", "resolved": "已定", "decided": "裁决", "void": "作废"}[str(item["status"])]
    head = f"{item['id']} [{status}{'·生产' if item.get('prod') else ''}{'·急' if item.get('urgent') else ''}] {item['at']} {_lines_text(item)}"
    if item["type"] == "ask":
        body = f"  问题：{item['question']}"
        if item.get("options"):
            body += "\n  选项：" + " / ".join(str(option) for option in item["options"])
        if item.get("recommend"):
            body += f"\n  推荐：{item['recommend']}"
        if item.get("resolved_by"):
            body += f"\n  由 {item['resolved_by']} 裁决"
    else:
        body = (
            f"  原话（{item['said_in']}）：{item['said']}\n"
            f"  理解（{item['by']}）：{item['understood']}"
        )
        if item.get("resolves"):
            body += f"\n  裁决待定事项 {item['resolves']}"
    if item.get("void_reason"):
        body += f"\n  作废原因：{item['void_reason']}"
    return f"{head}\n{body}"


def _balance_text(item: dict[str, object]) -> str:
    if not item["quota"]:
        return f"{item['line']} {item['week']} 周：没有用户给的额度；已记花费 {item['spent']}"
    return f"{item['line']} {item['week']} 周：额度 {item['quota']}，已用 {item['spent']}，余额 {item['remaining']}"


def _coordinator_text(record: dict[str, object] | None) -> str:
    if not record:
        return "协调人：未登记"
    address = f"（{record['address']}）" if record.get("address") else ""
    return f"协调人：{record['name']}{address}，自 {record['since']}，登记人 {record['set_by']}"


_STATE_TEXT = {"held": "持有", "expired": "已过期", "released": "已释放", "unclaimed": "未登记"}


def _env_text(items: list[dict[str, object]]) -> str:
    parts: list[str] = []
    for item in items:
        parts.append(f"共享环境 {item['env']}（触发分支：{'、'.join(item['triggers'])}）")
        for entry in item["repositories"]:
            slot = entry["slot"]
            state = _STATE_TEXT[str(entry["state"])]
            if slot is None:
                parts.append(f"  {entry['repository']}：{state}，当前版本未知")
                continue
            ref = f"（{slot['ref']}）" if slot["ref"] else ""
            pushed = f" · 推送版本 {str(slot['pushed_commit'])[:10]}" if slot.get("pushed_commit") else ""
            parts.append(
                f"  {entry['repository']}：{state} · {slot['line']} 登记版本 {str(slot['claimed_commit'])[:10]}{ref}{pushed}"
                f" · {slot['since']} 至 {slot['until']} · {slot['purpose']}"
            )
            if slot.get("config_change"):
                parts.append(f"    测试配置改动：{slot['config_change']}；回滚：{slot['rollback']}")
    return "\n".join(parts)


def cmd_coord_set(args: argparse.Namespace) -> None:
    config = _context(args, "登记协调人")
    record = coord.set_coordinator(
        config, name=args.name, address=args.address, by=args.by, dry_run=args.dry_run
    )
    text = _coordinator_text(record)
    if record.get("previous"):
        text += f"\n已替换 {record['previous']}。新协调人请重新挂好定时汇总。"
    _emit(args, "coord_set", record, text)


def cmd_coord_show(args: argparse.Namespace) -> None:
    config = _context(args)
    if not args.line:
        record = coord.get_coordinator(config)
        _emit(args, "coord_show", {"coordinator": record}, _coordinator_text(record))
        return
    view = coord.line_view(config, args.line)
    parts = [_coordinator_text(view["coordinator"]), _balance_text(view["balance"])]
    asks = view["open_asks"]
    parts.append(f"待定事项 {len(asks)} 条" + ("：" if asks else ""))
    parts.extend(_decision_text(item) for item in asks)
    decided = view["recent_decisions"]
    parts.append(f"最近裁决 {len(decided)} 条" + ("：" if decided else ""))
    parts.extend(_decision_text(item) for item in decided)
    if view["environments"]:
        parts.append(_env_text(view["environments"]))
    _emit(args, "coord_line", view, "\n".join(parts))


def cmd_coord_ask(args: argparse.Namespace) -> None:
    config = _context(args, "登记待定事项")
    record = coord.record_ask(
        config,
        question=args.question,
        options=args.option or [],
        recommend=args.recommend,
        urgent=args.urgent,
        lines=_split(args.lines),
        by=args.by,
        dry_run=args.dry_run,
    )
    _emit(args, "coord_ask", record, f"已登记待定事项 {record['id']}")


def cmd_coord_decide(args: argparse.Namespace) -> None:
    config = _context(args, "登记裁决")
    record = coord.record_decision(
        config,
        said=args.said,
        said_in=args.said_in,
        understood=args.understood,
        prod=args.prod,
        resolves=args.resolves,
        lines=_split(args.lines),
        by=args.by,
        dry_run=args.dry_run,
    )
    _emit(args, "coord_decide", record, f"已登记{'生产批准' if record['prod'] else '裁决'} {record['id']}")


def cmd_coord_decisions(args: argparse.Namespace) -> None:
    config = _context(args)
    items = coord.list_decisions(
        config, line=args.line or "", open_only=args.open, prod_only=args.prod
    )
    text = "\n".join(_decision_text(item) for item in items) or "没有记录"
    _emit(args, "coord_decisions", {"decisions": items}, text)


def cmd_coord_quota(args: argparse.Namespace) -> None:
    config = _context(args, "登记周额度")
    record = coord.set_quota(
        config,
        line=args.line,
        amount=args.amount,
        week=args.week,
        given_in=args.given_in,
        said=args.said,
        by=args.by,
        dry_run=args.dry_run,
    )
    _emit(args, "coord_quota", record, f"已登记 {record['line']} {record['week']} 周额度 {record['amount']}（{record['id']}）")


def cmd_coord_spend(args: argparse.Namespace) -> None:
    config = _context(args, "登记花费")
    record = coord.record_spend(
        config,
        line=args.line,
        purpose=args.purpose,
        estimate=args.estimate,
        approver=args.approver,
        by=args.by,
        dry_run=args.dry_run,
    )
    after = coord.balance(config, line=str(record["line"]))
    _emit(
        args,
        "coord_spend",
        {**record, "balance": after},
        f"已登记花费 {record['id']}，预估 {record['estimate']}\n{_balance_text(after)}",
    )


def cmd_coord_settle(args: argparse.Namespace) -> None:
    config = _context(args, "登记实际花费")
    record = coord.settle_spend(config, args.id, actual=args.actual, by=args.by, dry_run=args.dry_run)
    after = coord.balance(config, line=str(record["line"]), week=str(record["week"]))
    text = f"{args.id} 实际花费 {record['actual']}\n{_balance_text(after)}"
    if after["remaining"] and str(after["remaining"]).startswith("-"):
        text += "\n已超出该周额度，请告诉用户"
    _emit(args, "coord_settle", {**record, "balance": after}, text)


def cmd_coord_void(args: argparse.Namespace) -> None:
    config = _context(args, "作废记录")
    record = coord.void_entry(config, args.id, reason=args.reason, by=args.by, dry_run=args.dry_run)
    _emit(args, "coord_void", record, f"已作废 {args.id}（{record['id']}）")


def cmd_coord_balance(args: argparse.Namespace) -> None:
    config = _context(args)
    item = coord.balance(config, line=args.line, week=args.week)
    lines = [_balance_text(item)]
    for spend in item["spends"]:
        actual = f"，实际 {spend['actual']}" if spend["actual"] else "，未结算"
        lines.append(f"  {spend['id']} {spend['at']} {spend['purpose']}：预估 {spend['estimate']}{actual}，批准人 {spend['approver']}")
    _emit(args, "coord_balance", item, "\n".join(lines))


def cmd_coord_brief(args: argparse.Namespace) -> None:
    config = _context(args)
    facts = coord.brief(config, since_hours=args.since_hours)
    parts = [f"汇总区间 {facts['since']} — {facts['until']}", _coordinator_text(facts["coordinator"])]
    parts.append(f"新裁决 {len(facts['decisions'])} 条")
    parts.extend(_decision_text(item) for item in facts["decisions"])
    parts.append(f"待用户定 {len(facts['open_asks'])} 条（急的在前）")
    parts.extend(_decision_text(item) for item in facts["open_asks"])
    parts.append("本周额度：")
    parts.extend("  " + _balance_text(item) for item in facts["balances"])
    if facts["environments"]:
        parts.append(_env_text(facts["environments"]))
    parts.append(f"区间内花费记录 {len(facts['spends'])} 条；交付记录 {len(facts['delivery'])} 条")
    parts.extend(
        f"  {row['ts']} {row['task_id']} {row['phase']} {row['repository'] or ''}".rstrip()
        for row in facts["delivery"]
    )
    _emit(args, "coord_brief", facts, "\n".join(parts))


def register(sub: argparse._SubParsersAction) -> None:
    group = sub.add_parser("coord", help="工作区协调记录：协调人、裁决、周额度与花费、汇总素材")
    commands = group.add_subparsers(dest="coord_command", required=True)

    item = commands.add_parser("set", help="登记当前协调人；换人只改这一处")
    item.add_argument("--name", required=True, help="协调人会话名，其他会话按名字找它")
    item.add_argument("--address", default="", help="可选的地址")
    _write_args(item)
    item.set_defaults(func=cmd_coord_set)

    item = commands.add_parser("show", help="查看协调人；带 --line 时显示开工必读")
    item.add_argument("--line", default="", help="开发线：显示本线待定事项、最近裁决和本周余额")
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_coord_show)

    item = commands.add_parser("ask", help="登记一件待用户定的事；不急的攒到汇总时一起问")
    item.add_argument("--question", required=True)
    item.add_argument("--option", action="append", help="一个选项；可重复")
    item.add_argument("--recommend", default="", help="推荐的选项")
    item.add_argument("--urgent", action="store_true", help="急：不等汇总")
    item.add_argument("--lines", action="append", help="受影响的开发线，逗号分隔；省略为全工作区")
    _write_args(item)
    item.set_defaults(func=cmd_coord_ask)

    item = commands.add_parser("decide", help="登记用户裁决：逐字原话与记录人的理解分两栏")
    item.add_argument("--said", required=True, help="用户逐字原话")
    item.add_argument("--said-in", required=True, help="用户说这句话的窗口")
    item.add_argument("--understood", required=True, help="记录人的理解")
    item.add_argument("--prod", action="store_true", help="生产动作批准；必须是用户本人说的")
    item.add_argument("--resolves", default="", help="裁决的待定事项编号，例如 dec_3")
    item.add_argument("--lines", action="append", help="受影响的开发线，逗号分隔；省略为全工作区")
    _write_args(item)
    item.set_defaults(func=cmd_coord_decide)

    item = commands.add_parser("decisions", help="列出裁决与待定事项")
    item.add_argument("--line", default="")
    item.add_argument("--open", action="store_true", help="只看待定事项")
    item.add_argument("--prod", action="store_true", help="只看生产批准")
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_coord_decisions)

    item = commands.add_parser("quota", help="登记用户给某条线的周额度；同一周以最后一次为准")
    item.add_argument("--line", required=True)
    item.add_argument("--amount", required=True)
    item.add_argument("--week", default="", help="该周任意一天 YYYY-MM-DD；默认本周（周一至周日）")
    item.add_argument("--given-in", required=True, help="用户给额度的窗口")
    item.add_argument("--said", required=True, help="用户逐字原话")
    _write_args(item)
    item.set_defaults(func=cmd_coord_quota)

    item = commands.add_parser("spend", help="登记一笔花费；超出本周余额则拒绝")
    item.add_argument("--line", required=True)
    item.add_argument("--purpose", required=True)
    item.add_argument("--estimate", required=True, help="预估金额")
    item.add_argument("--approver", required=True, help="批准人")
    _write_args(item)
    item.set_defaults(func=cmd_coord_spend)

    item = commands.add_parser("settle", help="登记一笔花费的实际金额")
    item.add_argument("id", help="花费编号，例如 mon_4")
    item.add_argument("--actual", required=True)
    _write_args(item)
    item.set_defaults(func=cmd_coord_settle)

    item = commands.add_parser("void", help="作废一条裁决、额度或花费记录；不删除")
    item.add_argument("id", help="记录编号，例如 dec_3 或 mon_4")
    item.add_argument("--reason", required=True)
    _write_args(item)
    item.set_defaults(func=cmd_coord_void)

    item = commands.add_parser("balance", help="查看某条线一周的额度、花费和余额")
    item.add_argument("--line", required=True)
    item.add_argument("--week", default="")
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_coord_balance)

    item = commands.add_parser("brief", help="汇总素材：新裁决、待定事项、额度、花费与交付记录")
    item.add_argument("--since-hours", type=int, default=12)
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_coord_brief)


def cmd_env_status(args: argparse.Namespace) -> None:
    config = _context(args)
    if not config.environments and not args.env:
        _emit(args, "env_status", {"environments": []}, "工作区未声明共享环境（dyro.toml [environments.<id>]）")
        return
    items = env.env_status(config, args.env)
    _emit(args, "env_status", {"environments": items}, _env_text(items))


def cmd_env_claim(args: argparse.Namespace) -> None:
    from .cli import _repository_assignments

    config = _context(args, "登记共享环境租约")
    record = env.claim(
        config,
        args.env,
        line=args.line,
        repositories=_split(args.repos),
        hours=args.hours,
        purpose=args.purpose,
        config_change=args.config_change,
        rollback=args.rollback,
        accept_mixed=args.accept_mixed,
        take_over=args.take_over,
        refs=_repository_assignments(args.ref, "--ref"),
        by=args.by,
        dry_run=args.dry_run,
    )
    refs = dict(record["refs"])
    lines = [
        f"{record['line']} 持有 {record['env']} 至 {record['until']}："
        + "、".join(
            f"{repo} {str(commit)[:10]}" + (f"（{refs[repo]}）" if repo in refs else "")
            for repo, commit in dict(record["repos"]).items()
        )
    ]
    if record["took_over"]:
        lines.append("接管了：" + "、".join(record["took_over"]))
    for item in record["mixed"]:
        lines.append(f"注意：{item['repository']} 最后由 {item['line']} 登记（版本 {str(item['version'])[:10]}）")
    if record["unclaimed"]:
        lines.append("这些仓库从未登记，当前版本未知：" + "、".join(record["unclaimed"]))
    _emit(args, "env_claim", record, "\n".join(lines))


def cmd_env_release(args: argparse.Namespace) -> None:
    config = _context(args, "释放共享环境租约")
    record = env.release(
        config, args.env, line=args.line, repositories=_split(args.repos), by=args.by, dry_run=args.dry_run
    )
    _emit(args, "env_release", record, f"{record['line']} 已释放 {record['env']}：{'、'.join(record['repos'])}")


def cmd_env_push(args: argparse.Namespace) -> None:
    config = _context(args, "推送到共享环境")
    record = env.push(
        config, args.env, line=args.line, repositories=_split(args.repos), by=args.by, dry_run=args.dry_run
    )
    commits = dict(record["commits"])
    detail = "、".join(f"{repo} {str(commits[repo])[:10]}" if repo in commits else str(repo) for repo in record["repos"])
    text = f"{record['line']} → {record['branch']}：{detail}"
    if record["skipped"]:
        text += "\n未推送（没有独立 worktree）：" + "、".join(record["skipped"])
    _emit(args, "env_push", record, text)


_PROBE_TEXT = {
    "match": "一致",
    "mismatch": "不一致",
    "untracked": "未登记过，无从比较",
    "unknown": "读不到",
    "no_probe": "未配置探测",
}


def cmd_env_probe(args: argparse.Namespace) -> None:
    config = _context(args)
    report = env.probe(config, args.env, repositories=_split(args.repos))
    parts = [f"共享环境 {report['env']}" + {"yes": "（正在部署）", "unknown": "（是否在部署：未知）"}.get(str(report["deploying"]), "")]
    for item in report["repositories"]:
        line = f"  {item['repository']}：{_PROBE_TEXT[str(item['result'])]}"
        if item["deployed"]:
            line += f" · 环境里 {item['deployed']}"
        if item["expected"]:
            line += f" · {item['line']} 应为 {str(item['expected'])[:10]}"
        if item["reason"]:
            line += f" · {item['reason']}"
        parts.append(line)
    _emit(args, "env_probe", report, "\n".join(parts))


def register_env(sub: argparse._SubParsersAction) -> None:
    group = sub.add_parser("env", help="共享环境租约：哪条线占着哪个仓的部署位；推送前检查")
    commands = group.add_subparsers(dest="env_command", required=True)

    item = commands.add_parser("status", help="各共享环境每个仓的持有线、版本、期限与测试配置改动")
    item.add_argument("env", nargs="?", default="")
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_env_status)

    item = commands.add_parser("claim", help="为一条线登记共享环境租约；同一条线重复登记即刷新版本与期限")
    item.add_argument("env")
    item.add_argument("--line", required=True)
    item.add_argument("--repos", action="append", required=True, help="这次换的仓库，逗号分隔；没列的仓库保持原样")
    item.add_argument(
        "--ref",
        action="append",
        metavar="REPOSITORY=REF",
        help="实际部署的不是开发线分支时（如热修分支），写明该仓库的分支或提交；可重复",
    )
    item.add_argument("--hours", type=int, required=True, help="预计占用小时数（1 到 168）")
    item.add_argument("--purpose", required=True)
    item.add_argument("--config-change", default="", help="测试配置改动；填了就必须填 --rollback")
    item.add_argument("--rollback", default="", help="测试配置的回滚办法")
    item.add_argument("--accept-mixed", action="store_true", help="确认没换的仓库停在别的线的版本也能用")
    item.add_argument("--take-over", action="store_true", help="接管别的线仍在期限内的仓库")
    _write_args(item)
    item.set_defaults(func=cmd_env_claim)

    item = commands.add_parser("release", help="释放租约；环境里仍是最后推送的版本")
    item.add_argument("env")
    item.add_argument("--line", required=True)
    item.add_argument("--repos", action="append", help="只释放这些仓库，逗号分隔；默认本线持有的全部")
    _write_args(item)
    item.set_defaults(func=cmd_env_release)

    item = commands.add_parser("push", help="把开发线推到环境的 push_branch 触发部署；只推本线持有的仓库")
    item.add_argument("env")
    item.add_argument("--line", required=True)
    item.add_argument("--repos", action="append", help="只推这些仓库，逗号分隔；默认本线持有的全部")
    _write_args(item)
    item.set_defaults(func=cmd_env_push)

    item = commands.add_parser("probe", help="读回环境里实际运行的版本，和租约登记的版本比较；只读")
    item.add_argument("env")
    item.add_argument("--repos", action="append", help="只读这些仓库，逗号分隔")
    item.add_argument("--format", choices=("text", "json"), default="text")
    item.set_defaults(func=cmd_env_probe)
