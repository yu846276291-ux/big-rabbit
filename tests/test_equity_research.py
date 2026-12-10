import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from equity_backtest import forward, portfolios, replay
from equity_chains import members, score
from equity_sources import industries
from equity_report import blocks
from equity_store import day_path, digest, read_day
from processor import markdown
from equity_pipeline import collect_range
from equity_quality import SINA, TENCENT, compare, gate_summary, quality_gate


class GateTests(unittest.TestCase):
    def test_report_separates_source_capabilities_and_differences(self):
        clean = markdown(blocks(ROOT, "2026-11-26"))
        for label, value in (("独立读取股票数 / 计划", "64/64"), ("可比股票通过数 / 可比股票数", "64/64"),
                             ("可比字段通过数 / 可比字段数", "192/192"), ("四字段完整通过数 / 计划", "0/64")):
            self.assertIn(f"| {label} | {value} |", clean)
        self.assertIn("新浪历史日线不提供成交额", clean)
        self.assertNotIn("部分核验字段未取得或有差异", clean)
        self.assertNotIn("实际超差明细", clean)
        self.assertIn("920175 volume 差值 -800000，允许 ±7715.686", markdown(blocks(ROOT, "2026-06-16")))
        live = markdown(blocks(ROOT, "2026-12-09"))
        self.assertIn("| 四字段完整通过数 / 计划 | 64/64 |", live)
        self.assertNotIn("新浪历史日线不提供成交额", live)

    def evaluate(self, source, *, count=64, bad=0, missing=None, errors=()):
        checks = []
        for i in range(count):
            r = dict(code=f"{i:06}", close=10, pct_chg=.5, amount=1e7, volume=10000)
            ref = r.copy()
            if source == SINA:
                del ref["amount"]
            if i < bad:
                ref["volume"] += 200
            if missing and i == 0:
                ref.pop(missing)
            checks.append(compare(r, ref))
        return quality_gate(dict(quote_coverage=1, verification=dict(
            source=source, target=count, checks=checks, errors=list(errors))))

    def test_tencent_all_four_required_per_target(self):
        g = self.evaluate(TENCENT)
        self.assertTrue(g["ok"])
        self.assertEqual((g["observed"], g["passed"], g["full"], g["fields"]), (64, 64, 64, 256))
        for k in ("close", "pct_chg", "amount", "volume"):
            g = self.evaluate(TENCENT, missing=k)
            self.assertFalse(g["ok"])
            self.assertEqual((g["observed"], g["passed"], g["full"]), (64, 64, 63))
            self.assertIn(k, g["reasons"][0])

    def test_observation_does_not_imply_agreement(self):
        for source, n, succeeds in ((TENCENT, 1, False), (SINA, 1, True), (SINA, 2, False)):
            g = self.evaluate(source, bad=n)
            self.assertIs(g["ok"], succeeds)
            self.assertEqual((g["observed"], g["passed"], g["bad_stocks"]), (64, 64-n, n))
            self.assertIn("000000 volume 差值 +200", gate_summary(g))
            self.assertIn("±100", gate_summary(g))

    def test_sina_optional_amount_and_minimum_read_count(self):
        g = self.evaluate(SINA)
        self.assertTrue(g["ok"])
        self.assertEqual((g["fields"], g["passed"], g["full"]), (192, 64, 0))
        self.assertFalse(self.evaluate(SINA, count=49)["ok"])
        g = self.evaluate(SINA, errors=["TimeoutError"])
        self.assertFalse(g["ok"])
        self.assertIn("TimeoutError", gate_summary(g))

    def test_observed_reference_with_no_comparable_fields(self):
        checks = []
        for i in range(64):
            row = dict(code=str(i), close=10 if i < 49 else None, volume=None, amount=None)
            checks.append(compare(row, {"close": 10}))
        g = quality_gate(dict(quote_coverage=1, verification=dict(source=SINA, checks=checks, target=64)))
        self.assertEqual((g["observed"], g["compared"], g["passed"]), (64, 49, 49))
        self.assertFalse(g["ok"])

    def test_two_sources_cannot_pool_undersized_samples(self):
        checks = []
        for i in range(64):
            row = dict(code=str(i), close=10, pct_chg=1, amount=1e7, volume=10000)
            checks.append(dict(compare(row, row), source=TENCENT if i < 32 else SINA))
        g = quality_gate(dict(quote_coverage=1, verification=dict(source="混合", checks=checks, target=64)))
        self.assertEqual(g["full"], 64)
        self.assertFalse(g["ok"])
        self.assertIn("不跨来源", gate_summary(g))

    def test_measured_sina_floors_and_eight_preserved_exceptions(self):
        sina = []
        details = []
        for path in sorted((ROOT / "data/equity_quality").glob("*.json")):
            if not "2026-06-16" <= path.stem <= "2026-12-09":
                continue
            q = json.loads(path.read_bytes())
            g = quality_gate(q)
            self.assertTrue(g["ok"], gate_summary(g))
            if g["source"] == SINA:
                sina.append(g)
                details.extend(g["details"])
        self.assertEqual(len(sina), 119)
        self.assertEqual(min(g["passed"]/g["compared"] for g in sina), 63/64)
        self.assertEqual(min(g["passed_fields"]/g["fields"] for g in sina), 189/190)
        self.assertCountEqual([s.split()[0] for s in details],
                              "920175 920015 920599 920112 920808 920717 920375 920885".split())
        self.assertTrue(all("volume 差值" in s and "允许 ±" in s for s in details))


class ResearchTests(unittest.TestCase):
    def test_history_changes_no_lookahead_and_review_gate(self):
        m = dict(code="1", effective_from="2026-01-01", effective_to="2026-07-01", review="documented")
        chain = dict(
            members=[
                m,
                dict(m, code="2", effective_from="2026-07-01", effective_to=None),
                dict(m, code="3", review="pending"),
            ]
        )
        self.assertEqual([v["code"] for v in members(chain, "2026-06-30")], ["1"])
        self.assertEqual([v["code"] for v in members(chain, "2026-07-01")], ["2"])
        frame = pd.DataFrame(
            [
                ["000001", "2026-01-01", "480000", "2026-01-02"],
                ["000001", "2026-06-01", "270000", "2026-09-01"],
            ],
            columns=["symbol", "start_date", "industry_code", "update_time"],
        )
        self.assertEqual(industries(frame, "2026-07-01")["000001"], "银行")
        self.assertEqual(industries(frame, "2026-09-01")["000001"], "电子")

    def test_ties_partial_groups_and_qualification(self):
        rows = [
            dict(id=str(i), x=x, y=y, complete=complete, valid=3)
            for i, (x, y, complete) in enumerate(
                [(1, 2, True), (1, 2, True), (3, 2, True), (999, 10, False), (5, None, True)]
            )
        ]
        score(rows, dict(version="test", min_members=3, weights={"x": 50, "y": 50}))
        self.assertEqual([r["score"] for r in rows], [37.5, 37.5, 75, None, None])
        self.assertEqual(rows[0]["percentiles"], {"x": 25, "y": 50})
        self.assertNotEqual(rows[0]["factor_group"], rows[-1]["factor_group"])

    def test_forward_dates_missing_and_signal_selection(self):
        def point(j):
            return dict(
                date=str(j),
                regime="up",
                by_id={
                    str(k): dict(id=str(k), score=k, factor_group="g", return_pct=float(j))
                    for k in range(10)
                },
            )

        days = [point(j) for j in range(65)]
        self.assertAlmostEqual(forward(days, 0, "0", 3), 6.1106)
        self.assertIsNone(forward(days, 63, "0", 3))
        ranks = portfolios(days[60])["g"]
        days[21]["by_id"]["9"]["return_pct"] = None
        self.assertEqual(ranks[0]["id"], "9")
        result = replay(days, {}, dict(version="v", weights={}))
        self.assertIsNone(result["observations"][0]["forward"]["1"]["top"])
        self.assertEqual(result["folds"][0]["prior_end"], "19")
        self.assertEqual(result["observations"][0]["top"], ["9", "8", "7", "6", "5"])

    def test_real_archive_hashes_reports_and_units(self):
        verification = json.loads((ROOT / "data/a_share_research/2026-12-09.json").read_bytes())
        manifest = verification["provenance"]["archive_sha256"]
        self.assertEqual(len(manifest), 120)
        for day, sha in manifest.items():
            self.assertEqual(digest(day_path(ROOT, day, sha).read_bytes()), sha, day)
        meta, rows, _ = read_day(ROOT, "2026-12-08")
        stock = next(r for r in rows if r["code"] == "600519")
        self.assertEqual((stock["close"], stock["volume"]), (1502, 4033479))
        self.assertEqual(stock["amount"], 6113999599)
        self.assertEqual(len(verification["signal_dates"]), 60)
        self.assertEqual(verification["summary"]["10"]["top"]["n"], 60)
        self.assertTrue(all(len(d["top"]) == len(d["bottom"]) == 5 for d in verification["observations"]))
        self.assertTrue(all(meta["indices"][k] for k in meta["indices"]))
        text = markdown(blocks(ROOT, "2026-12-08"))
        self.assertIn("## 7. 市场广度与风格", text)
        self.assertIn("## 11. 数据质量", text)
        with TemporaryDirectory() as tmp:
            self.assertEqual(blocks(Path(tmp), "2026-12-08"), [])
            self.assertEqual(collect_range(Path(tmp), [], "2026-12-08"), [])
