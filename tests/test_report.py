import os
from copy import deepcopy
from datetime import date
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import collector
import mailer
import main
import processor as p

DAY = date(2026, 11, 26)


def sample():
    rows = [
        ("000001", "甲", 2, 3e8), ("600002", "乙", 2, 3e8 - 1),
        ("300003", "丙", 1, 1e9), ("000004", "丁", 1, 1e9 - 1),
        ("688005", "戊", 3, 4e8), ("920001", "北甲", 9, 2e9),
        ("bj000002", "北乙", 9, 2e9), ("430001", "北丙", 9, 2e9),
        ("830001", "北丁", 9, 2e9), ("600011", " *ST甲", 9, 2e9),
        ("600012", "ST乙", 9, 2e9), ("600013", "甲退", 9, 2e9),
        ("600014", "N甲", 9, 2e9), ("600015", "C乙", 9, 2e9),
    ]
    up = pd.DataFrame(rows, columns=["代码", "名称", "连板数", "成交额"]).assign(封板资金=1e8, 所属行业="电子")
    quotes = up[["代码", "名称", "成交额"]].copy()
    quotes["涨跌幅"] = [-7, -10, -6.99, -7, -8] + [-10] * (len(rows) - 5)
    quotes.loc[0, "成交额"] = 5e8
    quotes["收盘价"] = 10.0
    quotes["涨停价"] = 11.0
    quotes["跌停价"] = 9.0
    quotes.loc[[0, 4, 5], "涨停价"] = 10.0
    quotes.loc[1, "跌停价"] = 10.0
    concepts = [dict(code=str(i), name=name, pct=pct, status="ok", source="测试概念")
                for i, (name, pct) in enumerate(zip(["伪昨日涨停A", "mScI中国", "壳ST股", "ＡＩ手机"], [99, 100, -100, 1]))]
    return {"quotes": quotes, "source": "测试快照", "up": up, "prior": quotes,
            "members": pd.Series("电子", index=up["代码"]), "industries": pd.Series({"电子": 2.0}),
            "concepts": concepts}


class ReportTests(unittest.TestCase):
    def test_filters_amounts_and_exact_thresholds(self):
        day = p.build_snapshot(DAY, sample())
        self.assertEqual([r["code"] for r in day["limit_ladder"]], ["688005", "000001", "300003"])
        self.assertEqual([r["code"] for r in day["selloff"]], ["000004", "000001"])
        self.assertEqual(day["limit_ladder"][1]["amount_yi"], 3)
        self.assertEqual(day["limit_ladder"][1]["sealed_yi"], 1)
        self.assertEqual(day["market"]["max_streak"], 3)
        self.assertEqual(day["market"]["limit_up"], 2)
        self.assertEqual(day["market"]["limit_down"], 1)
        self.assertEqual(day["concept_count"], 1)
        for token in p.BLACKLIST:
            self.assertFalse(p.allowed_concept("前" + token.lower() + "后"))

    def test_windows_and_missing_sources(self):
        day = p.build_snapshot(DAY, sample())
        history = []
        for n in range(1, 12):
            d = deepcopy(day)
            d["date"] = f"2026-11-{n:02}"
            d["schema_version"] = 1
            d.pop("industry_rows")
            history.append(d)
        history[-2]["concept_missing"] = ["缺项"]
        history[-3]["industry"] = None
        self.assertEqual(p.hits(history[-5:], "top"),
                         [("概念", "ＡＩ手机", 4, "2026-11-11"), ("行业", "电子", 4, "2026-11-11")])
        self.assertTrue(all(row[2] == 9 for row in p.hits(history[-10:], "bottom")))
        raw = sample()
        raw.update(up=None, prior=None, concepts=None, members=None, industries=None)
        raw["quotes"] = raw["quotes"].drop(columns=["涨停价", "跌停价"])
        degraded = p.build_snapshot(DAY, raw)
        self.assertIn("今日接口暂缺", p.markdown(p.report([degraded], 1, "测试")))
        self.assertEqual(p.build_snapshot(DAY, raw, day), day)

    def test_backfill_dry_run_and_weekend(self):
        dates = [date(2026, 11, n) for n in (23, 24, 25, 26, 30)]
        with tempfile.TemporaryDirectory() as tmp, patch.object(main, "trade_dates", return_value=dates), \
                patch.object(main, "collect", side_effect=lambda *args: sample()) as fetch, patch.object(main, "send") as send:
            root = Path(tmp)
            main.run(dates[3], True, root)
            main.run(dates[2], True, root)
            report = root / "latest_report.md"
            preview = root / "output/preview.html"
            self.assertIn("数据日期：2026-11-26", report.read_text(encoding="utf-8"))
            self.assertIn("已积累 2 个交易日", report.read_text(encoding="utf-8"))
            self.assertIn("数据日期：2026-11-25", preview.read_text(encoding="utf-8"))
            before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
            main.run(date(2026, 11, 28), False, root)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(before, {f: f.read_bytes() for f in root.rglob("*") if f.is_file()})
            send.assert_not_called()

    def test_retry_intervals_and_ceiling(self):
        with patch("collector.time.sleep") as pause:
            def fail():
                raise TimeoutError()
            with self.assertRaises(collector.DataError):
                collector.retry("测试", fail)
            self.assertEqual(pause.call_count, 3)
            self.assertTrue(all(3 <= args[0] <= 5 for args, _ in pause.call_args_list))

    def test_mail_configuration_and_html(self):
        day = p.build_snapshot(DAY, sample())
        blocks = p.report([day], 1, "测试")
        rich = mailer.render_html(blocks + [("p", "<公司>")])
        self.assertIn("&lt;公司&gt;", rich)
        self.assertIn("viewport", rich)
        env = {"SMTP_HOST": "mail.example.org", "SMTP_PORT": "465", "SMTP_USER": "a@example.org",
               "SMTP_PASS": "example", "MAIL_TO": "b@example.org, c@example.org"}
        with patch.dict(os.environ, dict.fromkeys(env, "")), patch("mailer.smtplib.SMTP_SSL") as smtp:
            with self.assertLogs(level="INFO") as logs:
                mailer.send(day, "摘要", rich)
            self.assertIn("未配置 SMTP 环境变量，跳过邮件发送", logs.output[0])
            smtp.assert_not_called()
            with patch.dict(os.environ, env):
                server = smtp.return_value.__enter__.return_value
                server.send_message.return_value = {}
                mailer.send(day, "摘要", rich)
                args, kwargs = server.send_message.call_args
                self.assertEqual(kwargs["to_addrs"], ["b@example.org", "c@example.org"])
                self.assertEqual(args[0].get_body(("html",)).get_content().strip(), rich.strip())
                self.assertIn("最高3板", args[0]["Subject"])


if __name__ == "__main__":
    unittest.main()
