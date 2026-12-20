"""dyro env: shared-environment leases and the push gate."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from dyro import env
from dyro.config import load
from dyro.errors import DyroError, ValidationError
from dyro.workspace import create_line, push_line

from .support import WorkspaceCase, shell


LOCAL = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=LOCAL)
ENVIRONMENT = '''
[environments.staging]
repositories = ["api", "web"]
triggers = ["deploy/*", "hotfix/*", "feat/beta"]
'''


def at(moment: datetime):
    return lambda: moment


class EnvTests(WorkspaceCase):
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
