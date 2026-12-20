"""dyro coord: coordinator, decision log, weekly quota and spend ledger."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json

from dyro import coord
from dyro.cli import main
from dyro.config import load
from dyro.errors import DyroError
from dyro.events import read_events_fail_closed
from dyro.workspace import create_line

from .support import WorkspaceCase


LOCAL = timezone(timedelta(hours=8))
WEDNESDAY = datetime(2026, 12, 23, 10, 0, tzinfo=LOCAL)


def at(moment: datetime):
    return lambda: moment


class CoordTests(WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        self.config = load(self.root)
        create_line(self.config, line_id="alpha", branch="feat/alpha", base="main")
        create_line(self.config, line_id="beta", branch="feat/beta", base="main")

    def test_coordinator_handover_keeps_previous_name_and_logs_event(self) -> None:
        coord.set_coordinator(self.config, name="lead-a", by="user", clock=at(WEDNESDAY))
        record = coord.set_coordinator(self.config, name="lead-b", address="local", by="lead-a")

        self.assertEqual(coord.get_coordinator(self.config)["name"], "lead-b")
        self.assertEqual(record["previous"], "lead-a")
        kinds = [(event["kind"], event["facts"]["action"]) for event in read_events_fail_closed(self.config)]
        self.assertEqual(kinds, [("coord", "set"), ("coord", "set")])

    def test_decision_keeps_verbatim_and_reading_apart_and_resolves_ask(self) -> None:
        ask = coord.record_ask(
            self.config, question="Ship A or B?", options=["A", "B"], recommend="A",
            lines=["alpha"], by="lead",
        )
        decision = coord.record_decision(
            self.config, said="go with A", said_in="alpha window",
            understood="ship variant A this week", lines=["alpha"], resolves=ask["id"], by="lead",
        )

        items = {item["id"]: item for item in coord.list_decisions(self.config, line="alpha")}
        self.assertEqual(items[ask["id"]]["status"], "resolved")
        self.assertEqual(items[decision["id"]]["said"], "go with A")
        self.assertEqual(items[decision["id"]]["understood"], "ship variant A this week")
        with self.assertRaisesRegex(DyroError, "已结束"):
            coord.record_decision(
                self.config, said="B", said_in="w", understood="B", resolves=ask["id"], by="lead"
            )

        coord.void_entry(self.config, decision["id"], reason="wrong window", by="lead")
        self.assertEqual([item["id"] for item in coord.list_decisions(self.config, open_only=True)], [ask["id"]])

    def test_decision_requires_three_facts_and_refuses_credentials(self) -> None:
        with self.assertRaisesRegex(DyroError, "窗口"):
            coord.record_decision(self.config, said="ok", said_in="", understood="ok", by="lead")
        with self.assertRaisesRegex(DyroError, "凭据"):
            coord.record_decision(
                self.config, said="api_key=abcdefgh123", said_in="w", understood="x", by="lead"
            )
        with self.assertRaisesRegex(DyroError, "未登记的开发线"):
            coord.record_ask(self.config, question="q", lines=["ghost"], by="lead")

    def test_workspace_wide_items_reach_every_line_and_prod_filter(self) -> None:
        coord.record_decision(self.config, said="all", said_in="w", understood="all", by="lead")
        coord.record_decision(
            self.config, said="release", said_in="w", understood="r", prod=True, lines=["beta"], by="lead"
        )

        self.assertEqual(len(coord.list_decisions(self.config, line="alpha")), 1)
        self.assertEqual(len(coord.list_decisions(self.config, line="beta")), 2)
        self.assertEqual([item["said"] for item in coord.list_decisions(self.config, prod_only=True)], ["release"])

    def test_spend_is_refused_without_quota_or_over_balance(self) -> None:
        clock = at(WEDNESDAY)
        with self.assertRaisesRegex(DyroError, "没有用户给的额度"):
            coord.record_spend(self.config, line="alpha", purpose="p", estimate="1", approver="lead", by="lead", clock=clock)

        coord.set_quota(self.config, line="alpha", amount="100", given_in="alpha window", said="100 this week", by="lead", clock=clock)
        first = coord.record_spend(self.config, line="alpha", purpose="clip", estimate="60", approver="lead", by="lead", clock=clock)
        with self.assertRaisesRegex(DyroError, "超出本周额度"):
            coord.record_spend(self.config, line="alpha", purpose="more", estimate="40.01", approver="lead", by="lead", clock=clock)
        coord.record_spend(self.config, line="alpha", purpose="more", estimate="40", approver="lead", by="lead", clock=clock)

        coord.settle_spend(self.config, first["id"], actual="75.5", by="lead", clock=clock)
        self.assertEqual(coord.balance(self.config, line="alpha", clock=clock)["remaining"], "-15.50")
        coord.void_entry(self.config, first["id"], reason="refunded", by="lead", clock=clock)
        self.assertEqual(coord.balance(self.config, line="alpha", clock=clock)["remaining"], "60.00")
        self.assertEqual(coord.balance(self.config, line="beta", clock=clock)["quota"], "")

    def test_weeks_run_monday_to_sunday_and_latest_quota_wins(self) -> None:
        sunday = at(datetime(2026, 12, 27, 23, 0, tzinfo=LOCAL))
        monday = at(datetime(2026, 12, 28, 0, 30, tzinfo=LOCAL))
        coord.set_quota(self.config, line="alpha", amount="10", given_in="w", said="10", by="lead", clock=sunday)
        coord.set_quota(self.config, line="alpha", amount="30", given_in="w", said="30", by="lead", clock=sunday)
        coord.record_spend(self.config, line="alpha", purpose="p", estimate="25", approver="lead", by="lead", clock=sunday)

        self.assertEqual(coord.balance(self.config, line="alpha", clock=sunday)["week"], "2026-12-21")
        self.assertEqual(coord.balance(self.config, line="alpha", clock=sunday)["remaining"], "5.00")
        self.assertEqual(coord.balance(self.config, line="alpha", clock=monday)["quota"], "")
        self.assertEqual(
            coord.set_quota(self.config, line="alpha", amount="5", week="2026-12-31", given_in="w", said="5", by="lead")["week"],
            "2026-12-28",
        )
        with self.assertRaisesRegex(DyroError, "两位小数"):
            coord.set_quota(self.config, line="alpha", amount="1.005", given_in="w", said="x", by="lead")

    def test_workspace_timezone_puts_one_instant_in_one_week(self) -> None:
        config_path = self.root / "dyro.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8") + '\n[coord]\ntimezone = "Asia/Shanghai"\n', encoding="utf-8"
        )
        config = load(self.root)
        instant = datetime(2026, 12, 27, 17, 0, tzinfo=timezone.utc)  # Monday 01:00 in Shanghai
        coord.set_quota(config, line="alpha", amount="10", given_in="w", said="10", by="lead", clock=at(instant.astimezone(LOCAL)))
        record = coord.record_spend(config, line="alpha", purpose="p", estimate="5", approver="lead", by="lead", clock=at(instant))

        self.assertEqual(record["week"], "2026-12-28")
        config_path.write_text(config_path.read_text(encoding="utf-8").replace("Asia/Shanghai", "Mars/Base"), encoding="utf-8")
        with self.assertRaisesRegex(DyroError, "coord.timezone"):
            load(self.root)

    def test_rejects_oversized_amounts_paths_in_names_and_blank_line(self) -> None:
        with self.assertRaisesRegex(DyroError, "正数"):
            coord.set_quota(self.config, line="alpha", amount="1e30", given_in="w", said="x", by="lead")
        with self.assertRaisesRegex(DyroError, "路径或网址"):
            coord.record_ask(self.config, question="q", by="/Users/someone/session")
        with self.assertRaisesRegex(DyroError, "必须指定开发线"):
            coord.line_view(self.config, " ")

    def test_brief_and_settle_report_the_spend_week_without_voided_rows(self) -> None:
        # Far from the real clock the CLI uses, so "this week" cannot pass by accident.
        last_week = at(datetime(2026, 11, 4, 10, 0, tzinfo=LOCAL))
        coord.set_quota(self.config, line="alpha", amount="10", given_in="w", said="10", by="lead", clock=last_week)
        spend = coord.record_spend(self.config, line="alpha", purpose="p", estimate="5", approver="lead", by="lead", clock=last_week)
        settle = coord.settle_spend(self.config, spend["id"], actual="50", by="lead", clock=at(WEDNESDAY))
        self.assertEqual(settle["week"], "2026-11-02")

        out = StringIO()
        with redirect_stdout(out):
            main(["--root", str(self.root), "--dry-run", "coord", "settle", spend["id"], "--actual", "50", "--by", "lead"])
        self.assertIn("2026-11-02 周：额度 10.00，已用 50.00，余额 -40.00", out.getvalue())

        coord.void_entry(self.config, spend["id"], reason="refunded", by="lead", clock=at(WEDNESDAY))
        self.assertEqual(coord.brief(self.config, since_hours=24, clock=at(WEDNESDAY))["spends"], [])

    def test_truncated_log_fails_closed(self) -> None:
        coord.record_ask(self.config, question="q", by="lead")
        path = coord.coord_dir(self.config) / coord.DECISIONS_FILE
        path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")

        with self.assertRaisesRegex(DyroError, "COORD_LOG_INVALID"):
            coord.list_decisions(self.config)

    def test_brief_collects_recent_facts_with_urgent_asks_first(self) -> None:
        old = at(WEDNESDAY - timedelta(hours=30))
        coord.record_decision(self.config, said="old", said_in="w", understood="old", by="lead", clock=old)
        coord.record_decision(self.config, said="new", said_in="w", understood="new", by="lead", clock=at(WEDNESDAY))
        coord.record_ask(self.config, question="later", by="lead", clock=at(WEDNESDAY))
        coord.record_ask(self.config, question="now", urgent=True, by="lead", clock=at(WEDNESDAY))
        coord.set_quota(self.config, line="beta", amount="50", given_in="w", said="50", by="lead", clock=at(WEDNESDAY))
        self.config.ledger_file.write_text(
            json.dumps({"ts": "2026-12-23T01:00:00+00:00", "task_id": "alpha", "phase": "line_push", "repository": "api", "error": "x"}) + "\n",
            encoding="utf-8",
        )

        facts = coord.brief(self.config, since_hours=12, clock=at(WEDNESDAY + timedelta(hours=1)))

        self.assertEqual([item["said"] for item in facts["decisions"]], ["new"])
        self.assertEqual([item["question"] for item in facts["open_asks"]], ["now", "later"])
        self.assertEqual([item["line"] for item in facts["balances"]], ["beta"])
        self.assertEqual(facts["delivery"], [{"ts": "2026-12-23T01:00:00+00:00", "task_id": "alpha", "phase": "line_push", "repository": "api"}])

    def test_cli_requires_yes_and_prints_line_view(self) -> None:
        base = ["--root", str(self.root), "coord"]
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            main([*base, "quota", "--line", "alpha", "--amount", "20", "--given-in", "w", "--said", "20", "--by", "lead"])
        self.assertEqual(coord.balance(self.config, line="alpha")["quota"], "")

        out = StringIO()
        with redirect_stdout(out):
            main([*base, "quota", "--line", "alpha", "--amount", "20", "--given-in", "w", "--said", "20", "--by", "lead", "--yes"])
            main([*base, "spend", "--line", "alpha", "--purpose", "clip", "--estimate", "5", "--approver", "lead", "--by", "lead", "--yes", "--format", "json"])
            main([*base, "show", "--line", "alpha"])
        text = out.getvalue()
        self.assertIn('"remaining": "15.00"', text)
        self.assertIn("协调人：未登记", text)
        self.assertIn("额度 20.00，已用 5.00，余额 15.00", text)
