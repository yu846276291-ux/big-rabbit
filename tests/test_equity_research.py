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
