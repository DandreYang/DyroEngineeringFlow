"""dyro env: shared-environment leases and the push gate."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
import subprocess
import sys
import threading
import time

from dyro import env
from dyro.cli import main
from dyro.config import load
from dyro.errors import DyroError, ValidationError
from dyro.workspace import create_line, get_line, line_repository_path, push_line

from .support import WorkspaceCase, publish_origin_branch, shell


LOCAL = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=LOCAL)
ENVIRONMENT = '''
[environments.staging]
repositories = ["api", "web"]
triggers = ["deploy/*", "hotfix/*", "feat/beta"]
'''


def at(moment: datetime):
    return lambda: moment


def git_out(*args: str, cwd) -> str:
    return subprocess.run(("git", *args), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class EnvCase(WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        web = self.root / "repositories/web"
        web.mkdir(parents=True)
        shell("git", "init", "-b", "main", cwd=web)
        shell("git", "config", "user.name", "Test User", cwd=web)
        shell("git", "config", "user.email", "test@example.com", cwd=web)
        (web / "README.md").write_text("web\n", encoding="utf-8")
        shell("git", "add", "README.md", cwd=web)
        shell("git", "commit", "-m", "chore: initial", cwd=web)
        config_path = self.root / "dyro.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace("allow_push = false", "allow_push = true")
            + '\n[repositories.web]\npath = "repositories/web"\nmount = "clients/web"\n'
            + ENVIRONMENT,
            encoding="utf-8",
        )
        self.config = load(self.root)
        for line_id in ("alpha", "beta"):
            create_line(self.config, line_id=line_id, branch=f"feat/{line_id}", base="main", repositories=("api", "web"))

    def _claim(self, line: str, repos: list[str], **options):
        options.setdefault("clock", at(NOW))
        return env.claim(self.config, "staging", line=line, repositories=repos, hours=4, purpose="test", by="lead", **options)


class EnvTests(EnvCase):

    def test_config_rejects_unknown_repository_and_empty_triggers(self) -> None:
        config_path = self.root / "dyro.toml"
        original = config_path.read_text(encoding="utf-8")
        config_path.write_text(original.replace('["api", "web"]', '["api", "ghost"]'), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "ghost"):
            load(self.root)
        config_path.write_text(original.replace('triggers = ["deploy/*", "hotfix/*", "feat/beta"]', "triggers = []"), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "triggers"):
            load(self.root)

    def test_claim_refuses_held_slot_and_mixed_versions_until_confirmed(self) -> None:
        self._claim("alpha", ["api", "web"])

        with self.assertRaisesRegex(DyroError, "api 由 alpha 持有"):
            self._claim("beta", ["api"])
        with self.assertRaisesRegex(DyroError, "web 最后由 alpha 登记"):
            self._claim("beta", ["api"], take_over=True)
        record = self._claim("beta", ["api"], take_over=True, accept_mixed=True)

        self.assertEqual(record["took_over"], ["api"])
        self.assertEqual([item["repository"] for item in record["mixed"]], ["web"])
        states = {
            item["repository"]: (item["state"], item["slot"]["line"])
            for item in env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"]
        }
        self.assertEqual(states, {"api": ("held", "beta"), "web": ("held", "alpha")})

    def test_release_frees_slot_but_keeps_last_version_for_mixed_check(self) -> None:
        self._claim("alpha", ["api", "web"])
        env.release(self.config, "staging", line="alpha", by="lead", clock=at(NOW))

        with self.assertRaisesRegex(DyroError, "web 最后由 alpha 登记"):
            self._claim("beta", ["api"])
        self._claim("beta", ["api", "web"])
        with self.assertRaisesRegex(DyroError, "没有持有"):
            env.release(self.config, "staging", line="alpha", by="lead", clock=at(NOW))

    def test_config_change_needs_rollback_and_hours_are_bounded(self) -> None:
        with self.assertRaisesRegex(DyroError, "回滚"):
            self._claim("alpha", ["api", "web"], config_change="flag on")
        with self.assertRaisesRegex(DyroError, "租约时长"):
            env.claim(self.config, "staging", line="alpha", repositories=["api"], hours=0, purpose="p", by="lead")

    def test_push_gate_only_applies_to_trigger_branches(self) -> None:
        later = at(NOW + timedelta(hours=5))
        # feat/alpha matches no trigger: the gate stays out of the way.
        env.require_push_lease(self.config, line_id="alpha", pushes={"api": "feat/alpha"})
        with self.assertRaisesRegex(DyroError, "beta 没有持有：staging/api"):
            env.require_push_lease(self.config, line_id="beta", pushes={"api": "feat/beta"}, clock=at(NOW))

        self._claim("beta", ["api", "web"])
        env.require_push_lease(self.config, line_id="beta", pushes={"api": "feat/beta", "web": "feat/beta"}, clock=at(NOW))
        with self.assertRaisesRegex(DyroError, "staging/api"):
            env.require_push_lease(self.config, line_id="beta", pushes={"api": "feat/beta"}, clock=later)
        with self.assertRaisesRegex(DyroError, "alpha 没有持有：staging/web"):
            env.require_push_lease(self.config, line_id="alpha", pushes={"web": "hotfix/x"}, clock=at(NOW))

    def test_line_push_is_refused_before_any_git_push(self) -> None:
        with self.assertRaisesRegex(DyroError, "没有持有"):
            push_line(self.config, "beta", dry_run=True)
        # Without a matching trigger the push reaches git, which fails for lack of origin.
        with self.assertRaises(DyroError) as raised:
            push_line(self.config, "alpha", dry_run=True)
        self.assertNotIn("没有持有", str(raised.exception))

    def test_malformed_lease_row_fails_closed_with_stable_error(self) -> None:
        path = self.root / ".dyro/coord/env.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"id": "env_1", "type": "claim", "env": "staging"}\n', encoding="utf-8")

        with self.assertRaisesRegex(DyroError, "COORD_LOG_INVALID"):
            env.require_push_lease(self.config, line_id="beta", pushes={"api": "deploy/beta"})

    def test_workspace_without_environments_is_unchanged(self) -> None:
        config_path = self.root / "dyro.toml"
        config_path.write_text(config_path.read_text(encoding="utf-8").replace(ENVIRONMENT, ""), encoding="utf-8")
        config = load(self.root)

        env.require_push_lease(config, line_id="beta", pushes={"api": "deploy/beta"})
        with self.assertRaisesRegex(DyroError, "未声明共享环境"):
            env.env_status(config, "staging")


READ_DEPLOYED = "import pathlib; print(pathlib.Path('deployed.txt').read_text())"
PUSH_CONFIG = f'''push_branch = "deploy/{{line}}"
deploying = [{json.dumps(sys.executable)}, "-c", "raise SystemExit(0)"]

[environments.staging.probes.api]
argv = [{json.dumps(sys.executable)}, "-c", {json.dumps(READ_DEPLOYED)}]
commit = "build-([0-9a-f]+)"
'''


class EnvPushTests(EnvCase):
    def setUp(self) -> None:
        super().setUp()
        for repo in ("api", "web"):
            publish_origin_branch(self.root / f"repositories/{repo}", "main")
        config_path = self.root / "dyro.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace(ENVIRONMENT, ENVIRONMENT + PUSH_CONFIG),
            encoding="utf-8",
        )
        self.config = load(self.root)

    def _remote(self, repo: str, branch: str) -> str:
        return git_out("ls-remote", "origin", f"refs/heads/{branch}", cwd=self.root / f"repositories/{repo}")[:40]

    def _deployed(self, text: str) -> None:
        (self.root / "deployed.txt").write_text(text, encoding="utf-8")

    def test_config_rejects_push_branch_without_line_and_probe_outside_environment(self) -> None:
        config_path = self.root / "dyro.toml"
        original = config_path.read_text(encoding="utf-8")
        config_path.write_text(original.replace('"deploy/{line}"', '"deploy/shared"'), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "push_branch"):
            load(self.root)
        config_path.write_text(original.replace("probes.api]", "probes.ghost]"), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "probes.ghost"):
            load(self.root)
        config_path.write_text(original.replace('"build-([0-9a-f]+)"', '"(a)(b)"'), encoding="utf-8")
        with self.assertRaisesRegex(ValidationError, "commit"):
            load(self.root)

    def test_env_push_sends_held_repositories_to_push_branch_only(self) -> None:
        with self.assertRaisesRegex(DyroError, "没有持有 staging 的任何仓库"):
            env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))
        self._claim("alpha", ["api"], accept_mixed=True)
        line = get_line(self.config, "alpha")
        tip = git_out("rev-parse", "HEAD", cwd=line_repository_path(self.config, line, "api"))

        record = env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))

        self.assertEqual((record["branch"], record["repos"], record["commits"]), ("deploy/alpha", ["api"], {"api": tip}))
        self.assertEqual(self._remote("api", "deploy/alpha"), tip)
        self.assertEqual(self._remote("web", "deploy/alpha"), "")
        self.assertEqual(get_line(self.config, "alpha").remote_anchors, line.remote_anchors)
        slot = env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"][0]["slot"]
        self.assertEqual(slot["pushed_commit"], tip)
        # Asking for a repository the line does not hold is refused by the lease gate.
        with self.assertRaisesRegex(DyroError, "staging/web"):
            env.push(self.config, "staging", line="alpha", by="lead", repositories=["web"], clock=at(NOW))

    def test_probe_compares_deployed_commit_with_pushed_one(self) -> None:
        self._claim("alpha", ["api"], accept_mixed=True)
        tip = env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))["commits"]["api"]

        def results(text: str) -> dict[str, tuple[object, object]]:
            self._deployed(text)
            report = env.probe(self.config, "staging", clock=at(NOW))
            self.assertEqual(report["deploying"], "yes")
            return {item["repository"]: (item["result"], item["deployed"]) for item in report["repositories"]}

        self.assertEqual(results(f"image build-{tip[:9]}\n"), {"api": ("match", tip[:9]), "web": ("no_probe", "")})
        self.assertEqual(results("image build-0123456789\n")["api"], ("mismatch", "0123456789"))
        self.assertEqual(results("image latest\n")["api"], ("unknown", ""))
        (self.root / "deployed.txt").unlink()
        self.assertEqual(results("")["api"][0], "unknown")

    def test_default_commit_pattern_needs_a_bare_commit(self) -> None:
        config_path = self.root / "dyro.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8").replace('commit = "build-([0-9a-f]+)"\n', ""), encoding="utf-8"
        )
        self.config = load(self.root)
        self._deployed("abcdef1234567\n")
        self.assertEqual(env.probe(self.config, "staging", repositories=["api"])["repositories"][0]["deployed"], "abcdef1234567")
        self._deployed("container " + "f" * 64 + "\n")
        self.assertEqual(env.probe(self.config, "staging", repositories=["api"])["repositories"][0]["result"], "unknown")

    def test_cli_env_push_needs_yes_and_probe_prints_json(self) -> None:
        self._claim("alpha", ["api"], accept_mixed=True)
        base = ["--root", str(self.root), "env"]
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main([*base, "push", "staging", "--line", "alpha", "--by", "lead"])
        self.assertEqual(self._remote("api", "deploy/alpha"), "")
        out = StringIO()
        with redirect_stdout(out):
            main([*base, "push", "staging", "--line", "alpha", "--by", "lead", "--yes"])
            self._deployed("nothing here")
            main([*base, "probe", "staging", "--repos", "api", "--format", "json"])
        report = json.loads(out.getvalue().split("\n", 1)[1])
        self.assertEqual([item["result"] for item in report["repositories"]], ["unknown"])

    def test_claim_ref_records_the_deployed_branch_instead_of_the_line_tip(self) -> None:
        self._claim("alpha", ["api"], accept_mixed=True)
        tip = env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))["commits"]["api"]
        repo = self.root / "repositories/api"
        fix = git_out("commit-tree", "-p", "main", "-m", "fix: hot", "main^{tree}", cwd=repo)
        shell("git", "branch", "hotfix/one", fix, cwd=repo)
        self._deployed(f"build-{fix[:10]}")

        def state() -> tuple[str, str]:
            slot = env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"][0]["slot"]
            probed = env.probe(self.config, "staging", repositories=["api"], clock=at(NOW))["repositories"][0]
            return slot["ref"], probed["result"]

        self.assertEqual(state(), ("", "mismatch"))
        # The named branch wins over what this line pushed earlier.
        record = self._claim("alpha", ["api"], accept_mixed=True, refs={"api": "hotfix/one"})
        self.assertEqual((record["repos"], record["refs"]), ({"api": fix}, {"api": "hotfix/one"}))
        self.assertEqual(state(), ("hotfix/one", "match"))
        # Claiming again without a ref goes back to the line's own tip.
        self.assertEqual(self._claim("alpha", ["api"], accept_mixed=True)["repos"], {"api": tip})
        self.assertEqual(state(), ("", "mismatch"))

        log = (self.root / ".dyro/coord/env.jsonl").read_text(encoding="utf-8")
        for refs, message in (
            ({"web": "main"}, "web"),
            ({"api": "hotfix/ghost"}, "hotfix/ghost"),
            ({"api": "--all"}, "--all"),
        ):
            with self.subTest(refs=refs), self.assertRaisesRegex(DyroError, message):
                self._claim("alpha", ["api"], accept_mixed=True, refs=refs)
        self.assertEqual((self.root / ".dyro/coord/env.jsonl").read_text(encoding="utf-8"), log)

        out = StringIO()
        with redirect_stdout(out):
            main(["--root", str(self.root), "env", "claim", "staging", "--line", "alpha", "--repos", "api",
                  "--ref", "api=hotfix/one", "--hours", "4", "--purpose", "test", "--accept-mixed", "--by", "lead", "--yes"])
            main(["--root", str(self.root), "env", "status", "staging"])
        self.assertEqual(out.getvalue().count(f"{fix[:10]}（hotfix/one）"), 2)

    def test_push_rows_stay_readable_by_previous_release(self) -> None:
        self._claim("alpha", ["api"], accept_mixed=True)
        env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))
        rows = [json.loads(text) for text in (self.root / ".dyro/coord/env.jsonl").read_text(encoding="utf-8").splitlines()]
        # 0.7.21 requires repos to be a dict on claim rows and a list on every other row.
        for row in rows:
            self.assertIsInstance(row["repos"], dict if row["type"] == "claim" else list)
        # Renewing the lease keeps the pushed version: the environment still runs it.
        self._claim("alpha", ["api"], accept_mixed=True)
        slot = env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"][0]["slot"]
        self.assertEqual(slot["pushed_commit"], rows[-1]["commits"]["api"])

    def test_partial_push_failure_records_what_was_pushed(self) -> None:
        self._claim("alpha", ["api", "web"])
        hook = self.root / "repositories/web.origin.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)

        with self.assertRaisesRegex(DyroError, "已推送并登记：api"):
            env.push(self.config, "staging", line="alpha", by="lead", clock=at(NOW))

        slots = {item["repository"]: item["slot"] for item in env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"]}
        self.assertEqual(slots["api"]["pushed_commit"], self._remote("api", "deploy/alpha"))
        self.assertEqual(slots["web"]["pushed_commit"], "")

    def test_probe_does_not_wait_for_children_left_behind(self) -> None:
        script = (
            "import subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "print('abcdef1', child.pid)"
        )
        started = datetime.now()
        code, output, _ = env._probe_run((sys.executable, "-c", script), self.root)
        commit, pid = output.split()
        self.assertEqual((code, commit), (0, "abcdef1"))
        self.assertLess((datetime.now() - started).total_seconds(), 10)
        for _ in range(50):
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("probe left its child running")

    def test_take_over_waits_for_a_push_holding_the_anchor_lock(self) -> None:
        from dyro.line_ops import anchor_locks

        self._claim("alpha", ["api"], accept_mixed=True)
        done = threading.Event()

        def take_over() -> None:
            self._claim("beta", ["api"], take_over=True, accept_mixed=True)
            done.set()

        # A push past its lease check holds the anchor lock until git push ends.
        with anchor_locks(self.config, ["api"]):
            worker = threading.Thread(target=take_over)
            worker.start()
            self.assertFalse(done.wait(1.0))
            slot = env.env_status(self.config, "staging", clock=at(NOW))[0]["repositories"][0]["slot"]
            self.assertEqual(slot["line"], "alpha")
        worker.join(timeout=30)
        self.assertTrue(done.is_set())
