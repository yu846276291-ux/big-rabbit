"""Formula and date tests using synthetic prices and observations only."""
import json
import math
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from src_us_options import audit, history, reports
from src_us_options import research as r
from src_us_options.pilot import public_quality
from tests_us_options.test_analysis import CLOSE, DAY, SPOT, row

TODAY = str(DAY)
SESSIONS = [str(DAY - timedelta(days=i)) for i in range(100, -1, -1)
            if (DAY - timedelta(days=i)).weekday() < 5]
PRICES = {d: Decimal(100 if i % 2 == 0 else 110) for i, d in enumerate(SESSIONS[::-1])}


def pair(d, iv=.4):
    return [row(kind=k, dte=d, iv=iv, oi=17, volume=12) for k in ("call", "put")]


def compute(rows, spot=SPOT):
    return r.compute(rows, spot, CLOSE, SESSIONS, PRICES)


class TermTest(unittest.TestCase):
    def test_actual_call_put_diagnostic_and_move(self):
        c, p = pair(7)
        t = r.term([c, replace(p, iv=.42, mid=3)], SPOT, CLOSE)
        self.assertAlmostEqual(t["call_minus_put"]["value"], -.02)
        self.assertAlmostEqual(t["iv"]["value"], .41)
        self.assertEqual(t["move_pct"]["value"], 5)
        self.assertEqual(t["move_pct"]["price_range"], [95, 105])
        self.assertFalse(t["move_pct"]["earnings"])
        self.assertEqual(t["expiry"], "2026-12-29")
        self.assertTrue(t["diagnosis"]["outside_spread_parity"])

    def test_failed_iv_does_not_remove_valid_pair_price(self):
        c, p = pair(1)
        t = r.term([c, replace(p, iv=.8)], SPOT, CLOSE)
        self.assertIsNone(t["iv"]["value"])
        self.assertEqual(t["put_iv"]["status"], "diagnostic_only")
        self.assertIn("iv_disagreement", t["diagnosis"]["flags"])
        self.assertAlmostEqual(t["diagnosis"]["model_gap"], 0)
        self.assertAlmostEqual(t["diagnosis"]["provider_minus_model_gap"], -.4)
        self.assertTrue(t["diagnosis"]["short_dte"])
        self.assertEqual(t["move_pct"]["value"], 4)

    def test_no_replacement_for_stale_wide_async_and_missing(self):
        c, p = pair(1)
        for put in (replace(p, near=False), replace(p, spread=21),
                    replace(p, quote_time=CLOSE - timedelta(seconds=61)), None):
            t = compute([c] + ([put] if put else []) + pair(4))["iv"]["actual"]["nearest"]
            self.assertIsNone(t["move_pct"]["price_range"])
            self.assertEqual(t["dte"], 1)
            self.assertIsNone(t["iv"]["value"])

    def test_total_variance_and_no_extrapolation(self):
        result = compute(pair(5, .2) + pair(9, .3) + pair(14, .4))["iv"]
        t = result["fixed"]["7"]
        self.assertAlmostEqual(t["value"], math.sqrt((5*.04 + 9*.09)/2/7))
        self.assertEqual(t["sources"], [5, 9])
        self.assertEqual(result["actual"]["7"]["dte"], 5)
        self.assertEqual(result["fixed"]["14"]["method"], "exact")
        self.assertEqual(result["fixed"]["21"]["status"], "unbracketed")
        self.assertIsNone(result["actual"]["30"])

    def test_calendar_inversion_and_rejected_anchor(self):
        curves = compute(pair(6, .8) + pair(8, .1))["iv"]
        self.assertEqual(curves["fixed"]["7"]["status"], "invalid_variance")
        for d in (6, 7):
            result = compute(pair(4) + pair(d)[:1] + pair(8))["iv"]
            self.assertIsNone(result["fixed"]["7"]["value"])

    def test_no_lookahead_earnings(self):
        end = CLOSE + timedelta(days=7)
        event = {"verified": True, "source": "issuer", "known_at": CLOSE - timedelta(days=2),
                     "release_at": end - timedelta(hours=1), "expiry_close": end}
        self.assertTrue(r.covers_event(CLOSE, end.date(), event))
        curve = r.compute(pair(7), SPOT, CLOSE, SESSIONS, PRICES, events={str(end.date()): event})
        self.assertTrue(curve["iv"]["actual"]["7"]["move_pct"]["earnings"])
        for change in ({"verified": False}, {"known_at": end}, {"release_at": end + timedelta(hours=1)},
                       {"release_at": CLOSE}, {"known_at": CLOSE.replace(tzinfo=None)},
                       {"source": ""}, {"expiry_close": end + timedelta(days=1)}):
            self.assertFalse(r.covers_event(CLOSE, end.date(), {**event, **change}))

    def test_rv_annualized_stdev_and_iv_comparison(self):
        result = compute(pair(7, .35) + pair(30, .45))
        rv = result["rv"]["20"]["value"]
        self.assertAlmostEqual(rv, math.log(1.1)*math.sqrt(252*20/19))
        self.assertAlmostEqual(result["iv30_minus_rv20"]["value"], .45-rv)
        self.assertAlmostEqual(result["iv30_over_rv20"]["value"], .45/rv)
        self.assertAlmostEqual(result["iv"]["short_minus_medium"]["value"], -.1)
        self.assertAlmostEqual(result["rv"]["60"]["value"], math.log(1.1)*math.sqrt(252*60/59))

    def test_rv_gap_no_roll_and_unaligned_price(self):
        prices = dict(PRICES)
        del prices[SESSIONS[-8]]
        prices["2099-01-01"] = 10000
        rv = r.realized(prices, SESSIONS, SPOT)
        self.assertEqual(rv["10"]["n"], 6)
        self.assertIsNone(rv["10"]["value"])
        self.assertIsNotNone(rv["5"]["value"])
        self.assertEqual(r.realized(prices, SESSIONS, 101)["5"]["status"], "unaligned_end")
        result = r.compute(pair(30), SPOT, CLOSE, SESSIONS, dict.fromkeys(SESSIONS, SPOT))
        self.assertEqual(result["iv30_over_rv20"]["status"], "zero_rv")

    def test_independent_recalculation_and_tampering(self):
        rows = pair(6) + pair(8) + pair(30)
        m = compute(rows)
        counts = audit.check(m, rows, SPOT, SESSIONS, PRICES)
        self.assertEqual((counts["rv"], counts["atm_iv"], counts["pcr"]), (4, 3, 2))
        self.assertGreaterEqual(counts["interpolation"], 1)
        m["iv"]["expiries"][0]["move_pct"]["value"] = 9
        with self.assertRaises(audit.Mismatch):
            audit.check(m, rows, SPOT, SESSIONS, PRICES)


class FlowTest(unittest.TestCase):
    def test_volume_weighted_iv_eligible_denominator(self):
        rows = [row(volume=10, iv=.25), row(volume=30, iv=.45), row(volume=70, iv=None),
                row(volume=None), row(volume=0), row(volume=50, near=False),
                row(volume=100, spread=21), row(106, volume=200)]
        m = r.weighted_iv(rows, "volume")
        self.assertAlmostEqual(m["value"], .4)
        self.assertEqual((m["denominator"], m["known_weight"], m["missing_n"], m["zero_n"]),
                         (40, 260, 1, 1))
        self.assertEqual(m["status"], "partial")

    def test_volume_groups_bias_and_zero(self):
        rows = pair(7) + pair(8) + pair(21) + pair(22)
        rows.extend([row(108, "put", volume=24), row(kind="put", volume=None)])
        x = compute(rows)["pcr"]
        self.assertEqual(x["all"]["volume"]["value"], 1.5)
        self.assertEqual(x["core"]["volume"]["value"], 1)
        self.assertTrue(x["core"]["volume"]["asymmetric"])
        self.assertEqual(x["1_7"]["volume"]["call"]["sum"], 12)
        for missing, code in [(None, "missing_side"), (0, "zero_calls")]:
            self.assertEqual(r.ratio([row(volume=missing), row(kind="put")], "volume")["status"], code)
        self.assertEqual(r.ratio([row(), row(kind="put", volume=0)], "volume")["value"], 0)

    def test_oi_segregation_concentration_and_lag(self):
        date1, date2 = SESSIONS[-4], SESSIONS[-2]
        rows = [row(95+i, oi=10*i, oi_date=date1, dte=1+i) for i in range(1, 8)]
        rows += [row(111, oi=120, oi_date=date1), row(kind="put", oi=13, oi_date=date2, iv=.8)]
        m = compute(rows)
        self.assertEqual(m["oi_asof"], date2)
        self.assertIsNone(m["pcr"]["all"]["oi"]["value"])
        self.assertEqual(m["weighted_iv"]["oi"]["value"], .8)
        old = m["positions"][date1]
        self.assertEqual(old["lag_sessions"], 3)
        call = old["sides"]["call"]
        self.assertEqual((call["sum"], len(call["top"])), (400, 5))
        self.assertEqual(call["top"][0]["distance"], 11)
        self.assertEqual(call["within_pct"]["5"], 70)
        self.assertEqual(call["around_spot"]["5"], {"below_pct": 25, "at_pct": 12.5, "above_pct": 32.5})
        self.assertAlmostEqual(sum(call["expiry_pct"].values()), 100)
        self.assertIsNone(old["sides"]["put"]["sum"])

    def test_no_spot_no_core_but_preserve_flow(self):
        rows = [replace(x, distance=None) for x in pair(30)]
        item = compute(rows, spot=None)
        self.assertIsNone(item["iv"]["actual"]["nearest"])
        self.assertEqual(item["iv"]["selection"]["nearest"]["status"], "unaligned_spot")
        self.assertEqual(item["pcr"]["all"]["volume"]["value"], 1)
        self.assertIsNone(item["pcr"]["core"]["volume"]["value"])

    def test_rendered_report_and_public_field_boundary(self):
        item = compute(pair(7) + pair(30))
        item["collection"] = "ok"
        history.enrich(item, history.frame(item), {}, SESSIONS)
        q = {"us_date": TODAY, "session": "daily", "finished_cn": "now", "timing_status": "late",
                 "quality_status": "ok", "results": {"MU": {"protected": "hidden"}}, "secret": "hidden"}
        doc = reports.private_report(q, {"MU": item, "SPY": {"status": "calculation_failed"}})
        text = reports.markdown(json.loads(json.dumps(doc, allow_nan=False)))
        self.assertIn("样本不足", text)
        self.assertIn("近30天", text)
        self.assertIn("2027-01-21", text)
        self.assertIn("风险温度", text)
        self.assertNotIn("hidden", json.dumps(public_quality(q)))
