import os
import subprocess
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from src_us_technical.publish import publish, allowed


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def isolated_git(*repos):
    # A runner with no inherited author/committer, system config or implicit OS identity.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "EMAIL"}
    env.update(
        GIT_ALLOW_PROTOCOL="file",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_COUNT=str(len(repos) + 1),
        GIT_CONFIG_KEY_0="user.useConfigOnly",
        GIT_CONFIG_VALUE_0="true",
    )
    for i, repo in enumerate(repos, start=1):
        env[f"GIT_CONFIG_KEY_{i}"] = "safe.directory"
        env[f"GIT_CONFIG_VALUE_{i}"] = repo.resolve().as_posix()
    return patch.dict(os.environ, env, clear=True)


def fixture_commit(root, *args):
    git(root, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", *args)


class Publication(TestCase):
    def test_guard(self):
        for event in ("pull_request", "push"):
            self.assertFalse(allowed({"GITHUB_EVENT_NAME": event, "GITHUB_REF": "refs/heads/main"}))
        self.assertFalse(allowed({"GITHUB_EVENT_NAME": "schedule", "GITHUB_REF": "refs/heads/feature"}))

    def test_race(self):
        with TemporaryDirectory() as t:
            origin = Path(t) / "origin.git"
            a, b = Path(t) / "radar", Path(t) / "daily"
            with isolated_git(origin, a, b):
                git(t, "init", "--bare", "-b", "main", str(origin))
                git(t, "clone", str(origin), str(a))
                fixture_commit(a, "--allow-empty", "-m", "start")
                git(a, "push", "origin", "main")
                git(t, "clone", str(origin), str(b))
                (b / "us_latest_report.md").write_text("new daily")
                git(b, "add", "us_latest_report.md")
                fixture_commit(b, "-m", "daily")
                daily = git(b, "rev-parse", "HEAD")
                git(b, "push", "origin", "main")
                (a / "other.txt").write_text("ignore")
                doc = dict(as_of_et="2026-12-11", status="complete", run_id="sample")
                for ext in ("md", "html", "json"):
                    (a / f"us_technical_latest.{ext}").write_text(json.dumps(doc))
                with patch("src_us_technical.publish.validate_bundle", return_value=doc):
                    self.assertTrue(publish(a))
                    self.assertFalse(publish(a))
                keys = git(a, "config", "--local", "--name-only", "--list").splitlines()
                self.assertNotIn("user.name", keys)
                self.assertNotIn("user.email", keys)
                self.assertEqual(git(origin, "rev-parse", "main^"), daily)
                bot = "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"
                self.assertEqual(
                    git(origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "main"), f"{bot}|{bot}"
                )
                self.assertEqual(git(origin, "show", "main:us_latest_report.md"), "new daily")
                self.assertEqual(len(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines()), 4)
