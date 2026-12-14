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


class Publication(TestCase):
    def test_guard(self):
        for event in ("pull_request", "push"):
            self.assertFalse(allowed({"GITHUB_EVENT_NAME": event, "GITHUB_REF": "refs/heads/main"}))
        self.assertFalse(allowed({"GITHUB_EVENT_NAME": "schedule", "GITHUB_REF": "refs/heads/feature"}))

    def test_race(self):
        with TemporaryDirectory() as t:
            origin = Path(t) / "origin.git"
            a, b = Path(t) / "radar", Path(t) / "daily"
            safe = {
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_COUNT": "3",
                "GIT_AUTHOR_NAME": "test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }
            for i, p in enumerate([origin, a, b]):
                safe[f"GIT_CONFIG_KEY_{i}"] = "safe.directory"
                safe[f"GIT_CONFIG_VALUE_{i}"] = p.resolve().as_posix()
            with patch.dict(os.environ, safe):
                git(t, "init", "--bare", "-b", "main", str(origin))
                git(t, "clone", str(origin), str(a))
                git(a, "commit", "--allow-empty", "-m", "start")
                git(a, "push", "origin", "main")
                git(t, "clone", str(origin), str(b))
                (b / "us_latest_report.md").write_text("new daily")
                git(b, "add", "us_latest_report.md")
                git(b, "commit", "-m", "daily")
                git(b, "push", "origin", "main")
                (a / "other.txt").write_text("ignore")
                doc = dict(as_of_et="2026-12-11", status="complete", run_id="sample")
                for ext in ("md", "html", "json"):
                    (a / f"us_technical_latest.{ext}").write_text(json.dumps(doc))
                with patch("src_us_technical.publish.validate_bundle", return_value=doc):
                    self.assertTrue(publish(a))
                    self.assertFalse(publish(a))
                self.assertEqual(git(origin, "show", "main:us_latest_report.md"), "new daily")
                self.assertEqual(len(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines()), 4)
