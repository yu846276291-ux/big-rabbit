"""Synthetic checks plus consistency tests on the checked-in aggregate artifact."""

import json
import unittest

import numpy as np
import pandas as pd

from src_us_technical import diagnostics as d


def event(i, v, s="XYZ", **extra):
    return dict(
        i=i, symbol=s, net=v, gross=v + 0.12, mfe=3, mae=-3, excess=dict(SPY=v, QQQ=v, sector=v), **extra
    )


class Diagnostics(unittest.TestCase):
    def test_causal_volatility(self):
        f = pd.DataFrame(np.random.default_rng(42).normal(0, 0.01, (400, 2))).add(1).cumprod()
        original = d.volatility(f.iloc[:320])
        f.iloc[320:] *= 100
        pd.testing.assert_series_equal(original, d.volatility(f).iloc[:320])
        self.assertEqual(original.iloc[219], "unknown")
        self.assertNotEqual(original.iloc[220], "unknown")
        self.assertEqual(d.volatility(f).iloc[320], "high")

    def test_embargo(self):
        rows = [
            dict(date="02", maturity=m, status=s)
            for m, s in [("03", "ok"), ("04", "ok"), ("05", "ok"), (None, "pending"), ("04", "missing")]
        ]
        self.assertEqual(d.mature(rows, "02", "04"), rows[:2])
        self.assertFalse(d.mature(rows, "03", "04"))

    def test_cost_win_and_payoff(self):
        r = d.stats([event(1, 4), event(2, -2), event(3, 0)], 5)
        self.assertAlmostEqual(r["mean"], 2 / 3)
        self.assertAlmostEqual(r["win"], 100 / 3)
        self.assertEqual(r["ratio"], 2)
        self.assertEqual(r["median"], 0)
        for slip in (5, 10, 20):
            self.assertAlmostEqual(r["slip"][str(slip)], 2 / 3 - (slip - 5) * 0.02)
        self.assertIsNone(d.stats([], 5)["mean"])
        self.assertIsNone(d.stats([event(1, 3)], 5)["ratio"])

    def test_direction_and_buckets(self):
        self.assertEqual([d.signal(dict(family="C", direction=x)) for x in (0, 1, -1)], ["C0", "C+", "C-"])
        self.assertEqual([d.band(x) for x in (59.9, 60, 70, 80, 90, 100)], list(d.BANDS) + ["90–100"])
        with self.assertRaises(ValueError):
            d.band(101)

    def test_disjoint_chains(self):
        chains = [k for v in d.GROUPS.values() for k in v.split()]
        self.assertEqual(len(set(chains)), len(chains))
        self.assertEqual(set(chains), {v["chain"] for v in d.STOCKS.values()})

    def test_shift_with_absent_group(self):
        a = [event(1, 2, "X"), event(2, 1, "Y")]
        b = [event(4, -3, "X"), event(5, -5, "Z")]
        x = d.decomposition(a, b, "symbol")
        self.assertEqual(x["delta"], -5.5)
        self.assertAlmostEqual(x["within"] + x["mix"], -5.5)
        self.assertEqual(x["groups"]["Z"]["within"], 0)
        self.assertIsNone(x["groups"]["Y"]["after"]["mean"])

    def test_hac_keeps_empty_days_and_same_day_cluster(self):
        rows = [event(0, 1), event(0, 3), event(2, -4)]
        z = d.influence(rows, 4)
        np.testing.assert_allclose(z, [4 / 3, 0, -4 / 3, 0])
        self.assertAlmostEqual(d.interval(0, z, 1)[1], 1.96 * np.sqrt(32 / 9))
        self.assertAlmostEqual(d.interval(0, z, 3)[1], 1.96 * 4 / 3)
        self.assertEqual(d.difference(rows, rows, 4)["ci95"], [0, 0])
        self.assertIsNone(d.stats(rows[:2], 4)["ci95"])

    def test_bootstrap_resamples_whole_days(self):
        rows = [event(1, 1), event(1, -1), event(4, 0)]
        b = d.bootstrap(rows, 1, 6, 2, 150)
        self.assertEqual(b["ci95"], [0.0, 0.0])
        self.assertEqual(b, d.bootstrap(rows, 1, 6, 2, 150))

    def test_overlap_in_sessions(self):
        rows = [event(1, 2), event(1, 3, "T"), event(2, 4), event(4, 5)]
        dep = d.dependence(rows, 2, 5)
        self.assertEqual(dep["overlapping_pairs"], 3)
        self.assertEqual(dep["same_symbol_overlap"], 1)

    def test_portfolio_orders_and_cash(self):
        bars = {s: [dict(Open=100, Close=110 if s == "A" else 80)] * 4 for s in "AB"}
        picks = [
            dict(i=i, symbol=s, rank=r) for i, s, r in [(0, "B", 1), (0, "A", 0), (1, "A", 0), (2, "B", 0)]
        ]
        out = d.portfolio(picks, bars, 0, 3, 2, 1)
        self.assertEqual(out["orders"], dict(filled=1, duplicate=1, capacity=1, boundary=1))
        self.assertAlmostEqual(out["total"], 100 * (1.1 * 0.9994 / 1.0006 - 1))
        self.assertAlmostEqual(out["utilization"], 50)

    def test_missing_holding_is_not_silently_removed(self):
        bars = {"X": [dict(Open=100, Close=float("nan"))] * 2}
        with self.assertRaises(ValueError):
            d.portfolio([dict(i=0, symbol="X", rank=0)], bars, 0, 1, 1)

    def test_baseline_and_accounting(self):
        result = json.loads((d.ROOT / "data/us_technical/backtest_diagnostics.json").read_bytes())
        original = json.loads((d.ROOT / "docs/us-technical-evidence.json").read_bytes())
        self.assertEqual(result["meta"]["config"], original["config"])
        for h, item in result["horizons"].items():
            ref = original["horizons"][h]
            self.assertEqual(len(item["folds"]), 8)
            for period, baseline in (("full", ref), ("holdout", ref["holdout"])):
                group = item[period]
                picked = group["picks"]
                self.assertAlmostEqual(picked["mean"], baseline["first_pick"]["mean"])
                self.assertEqual(picked["n"], baseline["first_pick"]["mature"])
                for key in ("industry", "market", "vol", "pick_signal", "pick_scores"):
                    self.assertEqual(sum(v["n"] for v in group[key].values()), picked["n"])
                self.assertEqual(group["common"]["n"], result["horizons"]["10"][period]["picks"]["n"])
            a = item["attribution"]
            for v in a["benchmarks"].values():
                self.assertAlmostEqual(v["matched_change"] + v["excess_change"], a["change"]["delta"])
            for k in ("market", "vol", "industry", "signal", "bucket"):
                self.assertAlmostEqual(a[k]["within"] + a[k]["mix"], a["change"]["delta"])

    def test_report_is_reproducible_and_rejects_changed_data(self):
        from src_us_technical.diagnostic_report import render

        source = json.loads((d.ROOT / "data/us_technical/backtest_diagnostics.json").read_bytes())
        self.assertEqual(
            render(source), (d.ROOT / "docs/us-technical-backtest-diagnostics.md").read_text(encoding="utf8")
        )
        source["horizons"]["5"]["holdout"]["picks"]["n"] += 1
        with self.assertRaises(ValueError):
            render(source)
