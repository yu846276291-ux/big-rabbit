"""The research index must not change selection or silently drop non-chart names."""

from copy import deepcopy
from unittest import TestCase
from test_score import setup
from test_signals import bar
from src_us_technical.data import UNIVERSE
from src_us_technical.scoring import select
from src_us_technical.report import build, full_scan, ai_overview


class AIIndex(TestCase):
    def test_chart_limits_do_not_limit_research(self):
        tickers = "NVDA AMD AVGO MRVL QCOM ORCL MSFT AMZN PANW CHKP ZS CAT COST WMT MRNA".split()
        results = {s: setup(s) for s in tickers}
        results["MRNA"] = setup("MRNA", rvol=0.95)
        lists = select(results)
        baseline = deepcopy(lists)
        d = dict(
            date="2026-01-02",
            results=results,
            lists=lists,
            market={"state": "range"},
            changes=[],
            coverage={"status": "partial"},
            rows={s: bar() for s in results},
        )
        doc = build(d, "example", "2026-01-03T06:00:00+08:00", {}, {})
        self.assertEqual(doc["opportunities"], baseline["focus"])
        self.assertEqual(doc["ai_candidates"], baseline["ai"])
        self.assertLessEqual(len(doc["ai_candidates"]), 10)
        self.assertNotIn("MRNA", doc["ai_candidates"])
        self.assertIn("MRNA", doc["ai_scan"]["groups"]["candidate_70"])
        self.assertEqual(doc["securities"]["MRNA"]["opportunity"], 77)
        self.assertTrue(doc["securities"]["MRNA"]["events"])
        self.assertEqual(set(doc["ai_scan"]["symbols"]), set(tickers))
        self.assertEqual(set(doc["securities"]), set(tickers))
        self.assertEqual(len(doc["ai_scan"]["unavailable"]), len(UNIVERSE["stocks"]) - len(tickers))
        self.assertTrue(doc["ai_scan"]["clusters"]["半导体"]["alert"])
        self.assertIn("MRNA", " ".join(ai_overview(doc)))
        self.assertTrue(doc["holdout_observed"])

    def test_precursors_and_simultaneous_setups(self):
        row = setup(hi20=100, hi55=100, rvol=1.6, QQQ5=1, squeeze=1)
        events = {e["key"]: e for e in row["events"]}
        events["B20"]["ref"]["platform"] = True
        events["B55"]["ref"]["platform"] = False
        events["B55"]["retest_day"] = "2026-01-02"
        events["A"]["ref"].update(number=1, dry=True)
        index = full_scan({"NVDA": row}, [])
        for k in (
            "first_dry",
            "pullback",
            "platform",
            "breakout",
            "retest",
            "early",
            "confirmed",
            "squeeze",
            "relative",
        ):
            self.assertEqual(index["groups"][k], ["NVDA"], k)
        self.assertFalse(index["clusters"]["半导体"]["alert"])

    def test_risk_and_terminal_not_promoted(self):
        row = setup(High=103, Open=102, Low=91, Close=92, rvol=2)
        self.assertIn("NVDA", full_scan({"NVDA": row}, [])["groups"]["risk"])
        row = setup()
        for e in row["events"]:
            e["state"] = "invalid"
        index = full_scan({"NVDA": row}, [])
        self.assertEqual(index["groups"]["invalid"], ["NVDA"])
        self.assertFalse(index["groups"]["early"])
        self.assertFalse(index["groups"]["confirmed"])
        self.assertFalse(index["groups"]["pullback"])

    def test_cross_chain_concentration_deduplicates(self):
        rows = {s: setup(s) for s in ("NVDA", "COHR", "MSFT")}
        index = full_scan(rows, ["NVDA", "COHR", "MSFT"])
        combined = index["clusters"]["跨链AI硬件与云"]
        self.assertTrue(combined["alert"])
        self.assertEqual(combined["focus"], ["COHR", "MSFT", "NVDA"])
        self.assertFalse(index["clusters"]["半导体"]["alert"])
