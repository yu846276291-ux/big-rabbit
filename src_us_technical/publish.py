"""Production Git publication. No credential handling, force push, or general staging."""

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import time
from .report import validate_bundle
from .forward_log import Journal, verify_head, live_window
from .data import ET, sessions

FILES = {k: "us_technical_latest." + k for k in ("md", "json", "html")}

# Rebase recreates commits and needs the same committer as the initial commit.
BOT_CONFIG = (
    "-c",
    "user.name=github-actions[bot]",
    "-c",
    "user.email=41898282+github-actions[bot]@users.noreply.github.com",
)


def allowed(env):
    return (
        env.get("GITHUB_REPOSITORY") == "yu846276291-ux/big-rabbit"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_EVENT_NAME") in ("schedule", "workflow_dispatch")
        and env.get("RADAR_PRODUCTION") == "true"
    )


def publish(root, *, production=False):
    def git(*args, check=True):
        return subprocess.run(
            ["git", *BOT_CONFIG, *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf8",
            check=check,
        )

    if git("branch", "--show-current").stdout.strip() != "main":
        raise ValueError("production branch only")
    if git("diff", "--cached", "--name-only").stdout:
        raise ValueError("unexpected staged files")
    if not git("status", "--porcelain", "--", *FILES.values()).stdout:
        return False

    def verify():
        return validate_bundle({k: (root / p).read_text(encoding="utf8") for k, p in FILES.items()})

    doc = verify()
    if doc["status"] == "blocked":
        raise ValueError("quality gate")
    paths = list(FILES.values())
    pointer = doc.get("forward")
    if production or doc.get("origin") is not None:
        new_path = verify_head(root, doc)
        journal = Journal(root, sessions(doc["history_start"], doc["as_of_et"]), doc)
        if len(journal.events) != pointer["tracked_phases"]:
            raise ValueError("incomplete published history")
        if git("ls-files", "--", new_path).stdout:
            raise ValueError("immutable forward record already exists")
        paths.append(new_path)

    def check_window():
        if production and not live_window(doc["as_of_et"], datetime.now(ET)):
            raise ValueError("forward entry deadline passed")

    check_window()
    base = git("rev-parse", "HEAD").stdout.strip()
    git("add", "--", *paths)
    git("commit", "-m", "更新美股技术雷达 " + doc["as_of_et"], "--", *paths)
    for attempt in range(3):
        git("fetch", "origin", "main")
        current = git("show", "origin/main:" + FILES["json"], check=False)
        remote = {}
        if current.returncode == 0:
            remote = json.loads(current.stdout)
            if remote["run_id"] == doc["run_id"]:
                return False
            if remote["as_of_et"] > doc["as_of_et"] or (
                remote["as_of_et"] == doc["as_of_et"]
                and remote["status"] == "complete"
                and doc["status"] != "complete"
            ):
                raise ValueError("remote has a newer or more complete report")
        if pointer and pointer["previous"] != remote.get("forward", {}).get("head"):
            raise ValueError("remote forward chain changed; restart on latest main")
        if git(
            "diff",
            "--name-only",
            base,
            "origin/main",
            "--",
            "src_us_technical",
            "src_us",
            "requirements-us.txt",
            "requirements-us-technical.txt",
            "config/us_industry_chains.json",
            "config/us_custom_securities.json",
            "config/us_technical_*",
            "docs/us-technical.schema.json",
            "docs/us-technical-evidence.json",
            "data/us_technical_forward",
        ).stdout:
            raise ValueError("radar inputs changed; rerun on latest main")
        if git("rebase", "origin/main", check=False).returncode:
            git("rebase", "--abort", check=False)
            raise ValueError("publication conflict; no push")
        if verify()["run_id"] != doc["run_id"]:
            raise ValueError("unexpected rebase result")
        if pointer:
            verify_head(root, doc)
        check_window()
        if not git("push", "origin", "HEAD:main", check=False).returncode:
            return True
        time.sleep(attempt + 1)
    raise ValueError("concurrent push retry limit reached")


if __name__ == "__main__":
    if not allowed(os.environ):
        raise SystemExit("production workflow only")
    print("published", publish(Path.cwd(), production=True))
