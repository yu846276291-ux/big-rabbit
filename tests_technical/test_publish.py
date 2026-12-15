import os
import subprocess
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import yaml
from src_us_technical.data import ROOT
from src_us_technical.publish import publish, allowed


SHARED_FILES = (
    "requirements-us.txt",
    "requirements-us-technical.txt",
    "config/us_industry_chains.json",
    "config/us_custom_securities.json",
)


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


@contextmanager
def concurrent_update(path, content, *, initial=None):
    with TemporaryDirectory() as t:
        origin, radar, other = (Path(t) / name for name in ("origin.git", "radar", "other"))
        with isolated_git(origin, radar, other):
            git(t, "init", "--bare", "-b", "main", str(origin))
            git(t, "clone", str(origin), str(radar))
            if initial is not None:
                (radar / path).parent.mkdir(parents=True, exist_ok=True)
                (radar / path).write_text(initial)
                git(radar, "add", path)
            fixture_commit(radar, "--allow-empty", "-m", "start")
            git(radar, "push", "origin", "main")
            doc = dict(as_of_et="2026-12-11", status="complete", run_id="sample")
            for ext in ("md", "html", "json"):
                (radar / f"us_technical_latest.{ext}").write_text(json.dumps(doc))

            git(t, "clone", str(origin), str(other))
            git(other, "switch", "-c", "concurrent")
            (other / path).write_text(content)
            git(other, "add", path)
            fixture_commit(other, "-m", "concurrent update")
            git(other, "push", "origin", "HEAD:main")
            with patch("src_us_technical.publish.validate_bundle", return_value=doc):
                yield origin, radar, git(other, "rev-parse", "HEAD")


class Publication(TestCase):
    def test_guard(self):
        for event in ("pull_request", "push"):
            self.assertFalse(allowed({"GITHUB_EVENT_NAME": event, "GITHUB_REF": "refs/heads/main"}))
        self.assertFalse(allowed({"GITHUB_EVENT_NAME": "schedule", "GITHUB_REF": "refs/heads/feature"}))

    def test_race(self):
        with concurrent_update("us_latest_report.md", "new daily") as (origin, radar, daily):
            (radar / "other.txt").write_text("ignore")
            self.assertTrue(publish(radar))
            self.assertFalse(publish(radar))
            keys = git(radar, "config", "--local", "--name-only", "--list").splitlines()
            self.assertNotIn("user.name", keys)
            self.assertNotIn("user.email", keys)
            self.assertEqual(git(origin, "rev-parse", "main^"), daily)
            bot = "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"
            self.assertEqual(git(origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "main"), f"{bot}|{bot}")
            self.assertEqual(git(origin, "show", "main:us_latest_report.md"), "new daily")
            self.assertEqual(len(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines()), 4)

    def test_shared_input_race(self):
        for path in ("src_us/collector.py", *SHARED_FILES):
            with (
                self.subTest(path=path),
                concurrent_update(path, "new", initial="old") as (origin, radar, tip),
            ):
                self.assertEqual((radar / path).read_text(), "old")
                with self.assertRaisesRegex(ValueError, "rerun on latest main"):
                    publish(radar)
                self.assertEqual(git(origin, "rev-parse", "main"), tip)
                self.assertEqual(git(origin, "ls-tree", "-r", "--name-only", "main"), path)

    def test_shared_input_workflow_paths(self):
        workflow = (ROOT / ".github/workflows/us_technical_radar.yml").read_text(encoding="utf8")
        paths = yaml.load(workflow, Loader=yaml.BaseLoader)["on"]["pull_request"]["paths"]
        for path in ("src_us/**", *SHARED_FILES):
            self.assertIn(path, paths)
