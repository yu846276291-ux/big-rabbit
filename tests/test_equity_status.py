"""Exercise the production CLI, archive/report path and deferred SMTP entry point in isolation."""

from contextlib import chdir
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from test_recovery import DAY, DATES, complete_raw, main

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/daily_report.yml"


class ProductionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory, suffix in (
            ("equity_daily", ".jsonl.gz"),
            ("equity_quality", ".json"),
            ("a_share_analysis", ".json"),
        ):
            path = Path("data", directory, str(DAY) + suffix)
            (self.root / path).parent.mkdir(parents=True)
            shutil.copyfile(ROOT / path, self.root / path)
        # A complete synthetic classification scenario in the temporary fixture only.
        self.quality = self.root / "data/equity_quality" / f"{DAY}.json"
        q = json.loads(self.quality.read_bytes())
        q["industry_known"] = q["universe_count"]
        self.quality.write_text(json.dumps(q), encoding="utf8")
        self.out = self.root / "outputs"
        self.summary = self.root / "summary"
        self.enterContext(
            patch.dict(
                os.environ,
                dict(
                    GITHUB_OUTPUT=str(self.out),
                    GITHUB_STEP_SUMMARY=str(self.summary),
                    MAIL_CONFIGURED="true",
                ),
            )
        )
        self.enterContext(patch.object(main, "trade_dates", return_value=DATES))
        self.legacy = self.enterContext(
            patch.object(main, "collect", return_value=complete_raw())
        )
        self.collect = self.enterContext(
            patch("equity_run.collect_range", return_value=[])
        )
        self.analyse = self.enterContext(patch("equity_run.analyse"))

    def cli(self, equity=True):
        args = ["main", "--defer-mail", "--date", DAY.strftime("%Y%m%d")]
        if equity:
            args.append("--with-equity")
        run = main.run
        with (
            patch.object(sys, "argv", args),
            patch.object(
                main, "run", side_effect=lambda *a, **kw: run(*a, root=self.root, **kw)
            ),
        ):
            return main.main()

    def outputs(self):
        return dict(
            line.split("=", 1)
            for line in self.out.read_text(encoding="utf8").splitlines()
        )

    def deliver(self, *, refuse=False):
        env = dict(
            SMTP_HOST="smtp.invalid",
            SMTP_PORT="465",
            SMTP_USER="test",
            SMTP_PASS="test",
            MAIL_TO="fixture@example.invalid",
        )
        with (
            chdir(self.root),
            patch.dict(os.environ, env),
            patch.object(sys, "argv", ["mailer", str(DAY)]),
            patch("smtplib.SMTP_SSL") as smtp,
        ):
            server = smtp.return_value.__enter__.return_value
            server.send_message.return_value = (
                {"fixture@example.invalid": (550, b"rejected")} if refuse else {}
            )
            runpy.run_path(str(ROOT / "src/mailer.py"), run_name="__main__")
            server.send_message.assert_called_once()
            return server.send_message.call_args.args[0]

    def test_complete_cli_and_summary(self):
        self.assertEqual(self.cli(), 0)
        out = self.outputs()
        self.assertEqual(
            (out["equity_status"], out["used_archive"], out["report_generated"]),
            ("complete", "true", "true"),
        )
        for key in (
            "target_date",
            "equity_collection",
            "equity_analysis",
            "equity_reason",
        ):
            self.assertIn(key, self.summary.read_text(encoding="utf8"))

    def test_collection_partial_publishes_and_delivers_before_final_failure(self):
        self.collect.return_value = [str(DAY)]
        self.assertEqual(self.cli(), 20)
        out = self.outputs()
        self.assertEqual(
            (out["equity_status"], out["mail_date"], out["published"]),
            ("partial", str(DAY), "true"),
        )
        md = (self.root / "latest_report.md").read_text(encoding="utf8")
        self.assertEqual(
            [s.split(".")[0] for s in md.splitlines() if s.startswith("## ")],
            [f"## {i}" for i in range(1, 12)],
        )
        self.assertIn("逐股采集失败", md)
        self.assertIn("光通信", md)
        msg = self.deliver()
        self.assertIn(
            "逐股采集失败", msg.get_body(preferencelist=("html",)).get_content()
        )
        self.assertEqual(out["used_archive"], "true")

    def test_quality_exception_or_mismatch_propagates(self):
        q = json.loads(self.quality.read_bytes())
        q["verification"]["errors"].append("TimeoutError")
        self.quality.write_text(json.dumps(q), encoding="utf8")
        self.assertEqual(self.cli(), 20)
        self.assertIn("TimeoutError", self.outputs()["equity_reason"])

    def test_analysis_crash_preserves_report_and_reason(self):
        self.analyse.side_effect = RuntimeError("fixture")
        self.assertEqual(self.cli(), 21)
        self.assertEqual(self.outputs()["equity_status"], "failed")
        self.assertIn(
            "产业链分析异常（RuntimeError）",
            (self.root / "latest_report.md").read_text(encoding="utf8"),
        )
        self.assertTrue((self.root / "output/mail.html").exists())

    def test_core_failure_blocks_publication(self):
        self.legacy.side_effect = main.DataError("市场校验失败")
        self.assertEqual(self.cli(), 1)
        self.assertEqual(self.outputs()["report_generated"], "false")
        self.assertNotIn("mail_date", self.outputs())
        self.assertFalse((self.root / "latest_report.md").exists())

    def test_legacy_partial_independent_of_equity(self):
        self.legacy.return_value["industries"] = None
        self.assertEqual(self.cli(), 0)
        self.assertEqual(self.outputs()["equity_status"], "complete")
        self.assertIn("部分完成", self.summary.read_text(encoding="utf8"))

    def test_disabled_and_smtp_failure(self):
        self.assertEqual(self.cli(equity=False), 0)
        self.collect.assert_not_called()
        self.assertNotIn("equity_status", self.outputs())
        with self.assertRaisesRegex(SystemExit, "邮件投递未确认"):
            self.deliver(refuse=True)

    def test_reserved_mail_cannot_silently_skip(self):
        self.assertEqual(self.cli(), 0)
        with (
            chdir(self.root),
            patch.dict(os.environ, {"SMTP_HOST": ""}),
            patch.object(sys, "argv", ["mailer", str(DAY)]),
        ):
            with self.assertRaisesRegex(SystemExit, "SMTP 配置不完整"):
                runpy.run_path(str(ROOT / "src/mailer.py"), run_name="__main__")

    def workflow_shell(self, step, **env):
        flow = WORKFLOW.read_text(encoding="utf8").split(f"- name: {step}\n", 1)[1]
        script = textwrap.dedent(flow.split("\n      - name:", 1)[0].split("run: |\n", 1)[1])
        shell = shutil.which("bash") or str(Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe")
        return subprocess.run([shell, "-eo", "pipefail", "-c", script], cwd=self.root,
                              env=dict(os.environ, GITHUB_STEP_SUMMARY="job-summary", **env),
                              capture_output=True)

    def final_step(self, plan, outcome, expected, status):
        result = self.workflow_shell("作业结果", COLLECT="success", PUBLISH="success", PUSHED="true",
                                     MAIL_STATUS=plan, MAIL=outcome, EQUITY_STATUS="complete")
        self.assertEqual(result.returncode, expected, result.stderr)
        line = "邮件状态 " + status
        self.assertIn(line, (self.root/"job-summary").read_text(encoding="utf8"))
        if path := os.getenv("MAIL_TEST_SUMMARY"):
            with open(path, "a", encoding="utf8") as f:
                message = f"- 隔离验收 · {line}，投递步骤 {outcome}，生产最终步骤退出码 {expected}。"
                print(message, flush=True)
                print(message, file=f)

    def test_missing_config_publishes_before_failure(self):
        secrets = dict(SMTP_HOST="test.invalid", SMTP_PORT="465", SMTP_USER="placeholder",
                       SMTP_PASS=" ", MAIL_TO=",")
        with patch.dict(os.environ, secrets), patch.object(sys, "argv", ["mailer", "--check-config"]):
            with self.assertRaises(SystemExit) as ctx:
                runpy.run_path(str(ROOT / "src/mailer.py"), run_name="__main__")
        self.assertEqual(ctx.exception.code, 0)
        flags = self.outputs()
        self.assertEqual(flags, {"configured": "false", "missing": "SMTP_PASS, MAIL_TO"})
        with patch.dict(os.environ, dict(MAIL_CONFIGURED=flags["configured"], MAIL_MISSING=flags["missing"])):
            self.assertEqual(self.cli(), 0)
        out = self.outputs()
        self.assertEqual(out["mail_status"], "configuration_missing")
        self.assertNotIn("mail_date", out)
        self.assertIn("SMTP_PASS, MAIL_TO", self.summary.read_text(encoding="utf8"))
        self.assertFalse((self.root/"output/mail.html").exists())
        # Push with the production step to an empty, private-to-this-test local bare repository.
        self.enterContext(patch.dict(os.environ, dict(GIT_CONFIG_COUNT="0", GIT_CONFIG_GLOBAL=os.devnull,
                                                      GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")))
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=self.root)
        git("init", "-q", "-b", "main")
        git("init", "-q", "--bare", "test-origin.git")
        git("remote", "add", "origin", str(self.root/"test-origin.git"))
        published = self.workflow_shell("发布有实际变化的归档", GITHUB_OUTPUT="publish-output")
        self.assertEqual(published.returncode, 0, published.stderr)
        self.assertEqual(git("--git-dir=test-origin.git", "show", "main:latest_report.md").decode().splitlines(),
                         (self.root/"latest_report.md").read_text(encoding="utf8").splitlines())
        self.final_step(out["mail_status"], "skipped", 1, "configuration_missing")

    def test_no_new_task_does_not_require_smtp(self):
        self.assertEqual(self.cli(), 0)
        self.out.write_text("", encoding="utf8")
        with patch.dict(os.environ, {"MAIL_CONFIGURED": "false"}):
            self.assertEqual(self.cli(), 0)
        self.assertNotIn("mail_date", self.outputs())
        self.final_step(self.outputs().get("mail_status", ""), "skipped", 0, "not_required")

    def test_reserved_mail_outcomes_reach_final_step(self):
        self.assertEqual(self.cli(), 0)
        plan = self.outputs()["mail_status"]
        self.deliver()
        self.final_step(plan, "success", 0, "success")
        with self.assertRaisesRegex(SystemExit, "邮件投递未确认"):
            self.deliver(refuse=True)
        self.final_step(plan, "failure", 1, "delivery_failed")

    def test_production_workflow_orders_delivery_and_checks_final_status(self):
        flow = WORKFLOW.read_text(encoding="utf8")
        self.assertLess(flow.index("id: publish"), flow.index("id: mail"))
        self.assertLess(flow.index("id: mail"), flow.index("- name: 作业结果"))
        self.assertIn("20|21)", flow.split("id: publish")[0])
        self.assertIn(
            "if: steps.publish.outputs.pushed == 'true' && steps.collect.outputs.mail_date != ''",
            flow,
        )
        shell = shutil.which("bash")
        if not shell and os.name == "nt":
            shell = str(Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe")
        script = textwrap.dedent(
            flow.split("- name: 作业结果", 1)[1].split("run: |", 1)[1]
        )
        for state, expected in (
            ("complete", 0),
            ("skipped", 0),
            ("partial", 1),
            ("failed", 1),
            ("", 1),
        ):
            env = dict(
                os.environ,
                GITHUB_STEP_SUMMARY="job-summary",
                COLLECT="success",
                PUBLISH="success",
                PUSHED="true",
                MAIL="success",
                EQUITY_STATUS=state,
            )
            result = subprocess.run(
                [shell, "-c", script], cwd=self.root, env=env, capture_output=True
            )
            self.assertEqual(result.returncode, expected, result.stderr)
