"""Offline acceptance for the V1.1 quality statistics and session guard."""
import io
import json
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from src_us_options import analysis as a
from src_us_options import pilot as p
from tests_us_options.simulate import CAL, make_contract, simulate

CLOSE = datetime(2026, 12, 22, 16, tzinfo=p.ET)
DAY = CLOSE.date()
SPOT = Decimal(100)


def row(strike=100, kind="call", **kwargs):
    contract = p.standard_contract(make_contract("MU", kind, strike, DAY), "MU", DAY)
    snap = {"latestQuote": {"t": CLOSE.isoformat(), "bp": 1.95, "ap": 2.05},
            "impliedVolatility": .4, "greeks": {"gamma": .05}}
    return replace(a.observe(contract, snap, 10, CLOSE, SPOT, p.stamp), **kwargs)


class LayersTest(unittest.TestCase):
    def test_cumulative_moneyness_exact_edges_and_sides(self):
        rows = [row(s, k) for s in (79, 80, 90, 95, 100, 105, 110, 120, 121)
                for k in ("call", "put")]
        layers = a.layers(rows)["bands"]
        for key, n in [("within_5", 3), ("within_10", 5), ("within_20", 7), ("all", 9)]:
            self.assertEqual([layers[key][k]["n"] for k in ("both", "call", "put")],
                             [2 * n, n, n])

    def test_dte_partition_including_boundaries_and_intersection(self):
        rows = [row(100 if d % 2 else 110, dte=d) for d in (1, 7, 8, 14, 15, 21, 22, 35)]
        groups = a.layers(rows)["bands"]
        self.assertEqual([g["both"]["n"] for k, g in groups.items() if k.startswith("dte")],
                         [2, 2, 2, 2])
        self.assertEqual([g["both"]["n"] for k, g in groups.items() if k.startswith("core")],
                         [2, 0, 2, 1])
        self.assertIsNone(groups["core_8_14"]["both"]["coverage_pct"]["iv"])

    def test_bad_or_missing_spot_cannot_create_distance_or_atm(self):
        rows = [row(distance=None)]
        result = a.layers(rows)
        self.assertEqual(result["without_aligned_spot_n"], 1)
        self.assertEqual(result["bands"]["all"]["both"]["n"], 1)
        self.assertEqual(result["bands"]["within_20"]["both"]["n"], 0)
        self.assertIsNone(a.atm(rows, None))

    def test_known_weights_include_invalid_greeks(self):
        rows = [row(volume=90, oi=20, gamma=0), row(volume=10, oi=80, iv=None, gamma=None),
                row(volume=None, oi=None), row(volume=0, oi=0)]
        r = a.metrics(rows)
        for key, expected in [("volume_weighted_iv", 90), ("oi_weighted_gamma", 20)]:
            m = r[key]
            self.assertEqual((m["pct"], m["denominator"], m["positive_n"]), (expected, 100, 2))
            self.assertEqual((m["missing_n"], m["zero_n"]), (1, 1))
        self.assertEqual(r["coverage_pct"]["volume"], 75)
        self.assertEqual(r["coverage_pct"]["oi"], 75)

    def test_empty_weights_and_single_weight_privacy(self):
        result = a.metrics([row(volume=0, oi=None)])
        self.assertIsNone(result["oi_weighted_gamma"]["pct"])
        self.assertIsNone(result["volume_weighted_iv"]["pct"])
        single = a.metrics([row(volume=108763)])["volume_weighted_iv"]
        self.assertIsNone(single["denominator"])
        self.assertEqual(single["pct"], 100)

    def test_unusable_quotes_never_count_as_near_close(self):
        rows = [row(near=False, spread=None, mid=None, quote_time=None),
                row(near=False, spread=8)]
        r = a.metrics(rows)
        self.assertEqual(r["coverage_pct"]["two_sided"], 50)
        self.assertEqual(r["coverage_pct"]["iv"], 100)
        self.assertEqual(r["volume_weighted_iv"]["near_close_pct"], 0)
        self.assertEqual(r["spread_pct"]["n"], 1)

    def test_spread_percentiles_and_histogram(self):
        r = a.metrics([row(spread=s) for s in (5, 10, 20, 55)])["spread_pct"]
        self.assertEqual((r["p50"], r["p90"]), (15, 55))
        self.assertEqual([v for k, v in r.items() if k.endswith("_n")], [1, 1, 1, 1])

    def test_aligned_close_daily_raw_sip_history_across_pages(self):
        anchor = {"t": "2026-12-22T05:00:00Z", "c": 100.5}
        api = Mock()
        api.get.side_effect = [
            {"bars": {"MU": [anchor], "QQQ": [dict(anchor, t="2026-12-21T05:00:00Z")],
                      "AMD": [dict(anchor, c=0)], "AVGO": [dict(anchor, c=True)]},
             "next_page_token": "next"},
            {"bars": {"SPY": [anchor], "NBIS": [anchor, anchor],
                      "IREN": [dict(anchor, t="2026-12-22T00:00:00Z")],
                      "NVDA": [dict(anchor, t="2026-12-23T05:00:00Z")]}}]
        self.assertEqual(p.stock_closes(api, CLOSE), {"SPY": Decimal("100.5"), "MU": Decimal("100.5")})
        q = api.get.call_args_list[1]
        self.assertEqual(q.args[0], p.STOCK_BARS)
        self.assertEqual([q.kwargs[k] for k in ("timeframe", "feed", "adjustment", "page_token")],
                         ["1Day", "sip", "raw", "next"])
        self.assertEqual(q.kwargs["end"], CLOSE.isoformat())

    def test_public_report_omits_underlying_and_private_model_values(self):
        result = simulate(0)
        self.assertEqual(result["aligned_symbols"], 10)
        self.assertEqual(result["pooled"]["bands"]["all"]["both"]["n"], 100)
        self.assertTrue(result["accepted"])
        text = json.dumps(result) + p.summary(result)
        for field in ('"strike"', '"mid"', '"quote_time"', '"spot"', '"straddle_pct"',
                      '"atm_iv"', '261231C', '261231P'):
            self.assertNotIn(field, text)

    def test_layer_totals_and_legacy_coverages_reconcile(self):
        r = simulate(1)
        for item in r["results"].values():
            all_metrics = item["layers"]["bands"]["all"]["both"]
            self.assertEqual(item["contracts"], all_metrics["n"])
            for field in ("iv", "gamma"):
                self.assertEqual(item["coverage_pct"][field], all_metrics["coverage_pct"]["near_" + field])
                self.assertAlmostEqual(item["missing_pct"][field] + all_metrics["coverage_pct"][field], 100)
            self.assertEqual(sum(x["core_n"] for x in item["atm"]["by_expiry"]),
                             item["layers"]["bands"]["within_5"]["both"]["n"])
        for group in r["pooled"]["bands"].values():
            self.assertEqual(group["both"]["n"], group["call"]["n"] + group["put"]["n"])
            for m in group.values():
                for key in ("volume_weighted_iv", "oi_weighted_gamma"):
                    self.assertEqual(sum(m[key][k] for k in ("positive_n", "missing_n", "zero_n")),
                                     m["n"])


class ATMTest(unittest.TestCase):
    def test_inclusive_boundaries_for_atm_screen_and_spread(self):
        contract = p.standard_contract(make_contract("MU", "call", 100, DAY), "MU", DAY)
        snap = {"latestQuote": {"bp": .9, "ap": 1.1, "t": CLOSE.isoformat()},
                "impliedVolatility": .4}
        call = a.observe(contract, snap, 1, CLOSE, SPOT, p.stamp)
        put = row(kind="put", iv=.35, quote_time=CLOSE - timedelta(seconds=60))
        self.assertEqual(call.spread, 20)
        self.assertTrue(a.atm_expiry([call, put], SPOT)["atm_iv_pass"])

    def test_pair_arithmetic_and_no_private_values_in_report(self):
        call = row(iv=.36, mid=2.75)
        put = row(kind="put", iv=.40, mid=3.5)
        self.assertEqual(a.pair_values(call, put, SPOT), (.38, 6.25))
        r = a.atm([call, put], SPOT)["by_expiry"][0]
        self.assertTrue(r["atm_iv_pass"] and r["straddle_pass"])
        self.assertNotIn("6.25", str(r))

    def test_no_silent_reselection_of_better_quoted_strike_or_expiry(self):
        rows = [row(dte=1), row(101, dte=1), row(101, "put", dte=1)]
        rows += [row(kind=k, dte=d) for d in (7, 28, 32) for k in ("call", "put")]
        result = a.atm(rows, SPOT)
        self.assertEqual((result["nearest_dte"], result["near_30_dte"]), (1, 28))
        self.assertFalse(result["by_expiry"][0]["straddle_computable"])
        self.assertIn("incomplete_pair", result["by_expiry"][0]["flags"])
        self.assertIsNone(a.atm([row(dte=24)], SPOT)["near_30_dte"])

    def test_mismatched_or_stale_legs(self):
        for put in (row(101, "put"), row(kind="put", dte=1), row(kind="put", near=False),
                    row(kind="put", quote_time=CLOSE - timedelta(days=1))):
            self.assertEqual(a.pair_values(row(), put, SPOT), (None, None))

    def test_equidistant_strikes_favor_lower_and_straddle_without_iv(self):
        rows = [row(99, iv=None), row(99, "put"), row(101), row(101, "put")]
        result = a.atm_expiry(rows, SPOT)
        self.assertFalse(result["atm_iv_computable"])
        self.assertTrue(result["straddle_pass"])

    def test_distinguish_computable_and_screened(self):
        for put, reason in [(row(kind="put", quote_time=CLOSE - timedelta(seconds=61)), "asynchronous"),
                            (row(kind="put", spread=21), "wide_spread"),
                            (row(kind="put", iv=.51), "iv_disagreement")]:
            result = a.atm_expiry([row(), put], SPOT)
            self.assertTrue(result["atm_iv_computable"])
            self.assertFalse(result["atm_iv_pass"])
            self.assertIn(reason, result["flags"])
            self.assertEqual(result["straddle_pass"], reason == "iv_disagreement")


class ScheduleTest(unittest.TestCase):
    def test_skip_both_triggers_by_actual_et_session_before_data_calls(self):
        for verify in [False, True]:
            now = CLOSE + timedelta(hours=12 if verify else 2)
            api = Mock(calls=1, retries=0, limited=0)
            api.get.return_value = CAL[:2] if verify else [CAL[1]]
            completed = Mock(return_value=True)
            r = p.collect(api, None, now, completed=completed, verify_latest=verify)
            completed.assert_called_once_with(DAY)
            self.assertEqual((r["status"], r["reason"]), ("skipped", "already_collected"))
            self.assertEqual(api.get.call_count, 1)

    def test_artifact_requires_matching_origin_ref_date_and_quality(self):
        env = {"GITHUB_REPOSITORY_ID": "12", "GITHUB_REF_NAME": "main",
               "GITHUB_REPOSITORY": "demo/project", "ACTIONS_READ_TOKEN": "fixture"}
        run = {"repository_id": 12, "head_repository_id": 12, "head_branch": "main"}
        item = {"name": "options-v121-ok-2026-12-22", "workflow_run": run, "expired": False}
        with patch.dict(os.environ, env), patch.object(p, "build_opener") as build:
            for data, expected in [(item, True), (dict(item, expired=True), False),
                                   (dict(item, name="options-v11-ok-2026-12-22"), False),
                                   (dict(item, name="options-v12-ok-2026-12-22"), False),
                                   (dict(item, name="options-v121-partial-2026-12-22"), False),
                                   (dict(item, name="options-v121-ok-2026-12-21"), False),
                                   (dict(item, workflow_run=dict(run, head_branch="other")), False),
                                   (dict(item, workflow_run=dict(run, head_repository_id=99)), False)]:
                response = {"artifacts": [data], "total_count": 1}
                build.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
                self.assertEqual(p.prior_success(DAY), expected)
            build.return_value.open.side_effect = OSError("secret")
            with self.assertRaisesRegex(p.Problem, "^history_unavailable$"):
                p.prior_success(DAY)

    def test_quality_failure_and_delay_are_independent(self):
        now = CLOSE + timedelta(hours=1)
        api = Mock(calls=1, limited=0, retries=0)
        api.get.return_value = [CAL[1]]
        with patch.object(p, "stock_closes", return_value={}), \
                patch.object(p, "probe", return_value={"status": "ok"}):
            r = p.collect(api, None, now, lambda: now + timedelta(hours=4))
        self.assertEqual((r["quality_status"], r["timing_status"], r["status"]),
                         ("partial", "late", "partial"))
        self.assertFalse(r["accepted"])

    def test_late_success_records_marker_without_claiming_acceptance(self):
        r = simulate(0)
        r.update(accepted=False, status="late", timing_status="late", before_deadline=False)
        with TemporaryDirectory() as d:
            path = Path(d)
            env = {"GITHUB_OUTPUT": str(path / "out"), "APCA_API_KEY_ID": "TESTID",
                   "APCA_API_SECRET_KEY": "TESTSECRET", "OPTIONS_REPORT": str(path / "quality")}
            with patch.dict(os.environ, env, clear=True), patch.object(p, "collect", return_value=r), \
                    patch("sys.stdout", new_callable=io.StringIO) as stdout:
                self.assertEqual(p.main(), 0)
                self.assertIn("::warning::", stdout.getvalue())
            self.assertIn("artifact=options-v121-ok-2026-12-21", (path / "out").read_text())
            text = (path / "quality").read_text()
            self.assertNotIn("TESTSECRET", text)
            self.assertFalse(json.loads(text)["accepted"])
