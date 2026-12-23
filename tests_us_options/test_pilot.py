import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from src_us_options import pilot as p
from tests_us_options.simulate import CAL, make_contract, simulate

START = date(2026, 12, 21)
NOW = datetime(2026, 12, 22, 17, 30, tzinfo=p.ET)
CLOSE = NOW.replace(hour=16, minute=0)
SYM = "MU261231C00100000"
PUT = "MU261231P00100000"


def contract(name=SYM):
    return dict(make_contract("MU", "put" if name == PUT else "call", 100, START), symbol=name)


def parsed(name=SYM):
    return p.standard_contract(contract(name), "MU", CLOSE.date())


def snap(t="2026-12-22T20:59:59.987654321Z", bid=0.8, ask=0.9):
    return {"latestQuote": {"bp": bid, "ap": ask, "t": t},
            "greeks": {"gamma": 0.01}, "impliedVolatility": 0.58}


def fake(*seq):
    return Mock(get=Mock(side_effect=seq), calls=1, limited=0, retries=0)


class SessionTest(unittest.TestCase):
    def test_holiday_and_weekend(self):
        for d in [25, 26, 27]:
            self.assertEqual(p.trading_window(fake(CAL), START, NOW.replace(day=d))[0],
                             "non_trading_day")

    def test_early_close(self):
        early = NOW.replace(day=24, hour=13, minute=34)
        self.assertEqual(p.trading_window(fake(CAL), START, early)[0], "too_early")
        self.assertEqual(p.trading_window(fake(CAL), START,
                                          early + timedelta(minutes=1))[0], 4)

    def test_five_then_stop(self):
        self.assertEqual(p.trading_window(fake(CAL), START, NOW.replace(day=28))[0], 5)
        self.assertEqual(p.trading_window(fake(CAL), START, NOW.replace(day=29))[0],
                         "finished")
        self.assertEqual(p.trading_window(fake(), START, NOW + timedelta(days=31))[0],
                         "expired")

    def test_future_start(self):
        self.assertEqual(p.trading_window(fake(), START + timedelta(days=7), NOW)[0],
                         "before_start")

    def test_daily_holiday_and_open(self):
        self.assertEqual(p.trading_window(fake([]), None, NOW)[0], "non_trading_day")
        api = fake([CAL[1]])
        self.assertEqual(p.trading_window(api, None, NOW), ("daily", CLOSE))
        self.assertEqual(api.get.call_args.kwargs, {"start": NOW.date(), "end": NOW.date()})

    def test_verify_latest_before_open(self):
        early = NOW.replace(hour=3)
        api = fake(CAL[:2], {"bars": {}})
        with patch.object(p, "probe", return_value={"status": "ok"}) as probe:
            r = p.collect(api, None, early, lambda: early, verify_latest=True)
        self.assertEqual(r["us_date"], "2026-12-21")
        self.assertEqual(r["session"], "verify_latest")
        self.assertEqual(probe.call_args.args[-1], CLOSE - timedelta(days=1))
        self.assertFalse(r["before_deadline"])
        self.assertIn("不计入", p.summary(r))

    def test_verify_latest_does_not_mix_intraday_snapshots(self):
        for hour in [10, 15, 16]:
            window = p.trading_window(fake(CAL[:2]), None, NOW.replace(hour=hour),
                                      verify_latest=True)
            self.assertEqual(window, ("too_early", None))

    def test_malformed_or_unrelated_calendar(self):
        for response in (None, CAL, [CAL[1]] * 2, [None], [dict(CAL[1], close="27:00")]):
            with self.assertRaisesRegex(p.Problem, "bad_calendar"):
                p.trading_window(fake(response), None, NOW)

    def test_dst(self):
        self.assertEqual(NOW.astimezone(p.CN).hour, 6)
        self.assertEqual(NOW.replace(month=7, hour=18).astimezone(p.CN).hour, 6)

    def test_daily_schedule_uses_correct_et_date_in_summer_and_winter(self):
        for month, expected_hour in [(7, 18), (12, 17)]:
            start = datetime(2026, month, 23, 6, 30, tzinfo=p.CN)
            day = date(2026, month, 22)
            at = start.astimezone(p.ET).replace(hour=0, minute=0).isoformat()
            api = fake([{"date": str(day), "close": "16:00"}],
                       {"bars": {s: [{"t": at, "c": 100}] for s in p.SYMBOLS}})
            with patch.object(p, "probe", return_value={"status": "ok"}):
                r = p.collect(api, None, start, Mock(return_value=start))
            self.assertEqual(start.astimezone(p.ET).hour, expected_hour)
            self.assertEqual((r["us_date"], r["status"], r["before_deadline"]),
                             (str(day), "ok", True))


class DataTest(unittest.TestCase):
    def test_contract_fields_and_dte_boundaries(self):
        for dte in [-1, 0, 1, 35, 36]:
            expiry = CLOSE.date() + timedelta(days=dte)
            code = f"MU{expiry:%y%m%d}P00100250"
            row = dict(contract(PUT), symbol=code, strike_price="100.25", expiration_date=str(expiry))
            c = p.standard_contract(row, "MU", CLOSE.date())
            if dte in (1, 35):
                self.assertEqual((c.kind, c.strike, c.expiration, c.open_interest),
                                 ("put", Decimal("100.25"), expiry, 0))
            else:
                self.assertIsNone(c)

    def test_reject_adjusted_mismatched_or_malformed_contracts(self):
        leg = contract()["deliverables"][0]
        for field, invalid in {
            "status": ["inactive"], "size": ["10", None], "multiplier": ["50"],
            "underlying_symbol": ["AMD"], "root_symbol": ["MU1"], "symbol": [PUT, "MU1"],
            "strike_price": ["100.0001", "NaN", "0", "bad", "101"],
            "type": ["put", None, "other"], "expiration_date": ["20261231", "2026-12-30"],
            "deliverables": [[], None, [leg, leg], [dict(leg, type="cash")],
                             [dict(leg, amount="99")], [dict(leg, delayed_settlement=True)],
                             [dict(leg, symbol="AMD")]],
        }.items():
            for value in invalid:
                with self.subTest(field=field, value=value):
                    row = dict(contract(), **{field: value})
                    self.assertIsNone(p.standard_contract(row, "MU", CLOSE.date()))

    def test_missing_greeks_independent_of_quote_quality(self):
        stale = snap("2026-12-21T20:59:00Z")
        stale["greeks"]["gamma"] = 0
        r = p.quality({SYM: parsed(), PUT: parsed(PUT)}, {SYM: stale}, CLOSE)
        self.assertEqual(r["missing_pct"], {"gamma": 50, "iv": 50})
        self.assertEqual(r["coverage_pct"]["near_close"], 0)
        for value in [float("nan"), float("inf"), -1, 10 ** 400, True, None, "0.5"]:
            q = dict(snap(), impliedVolatility=value, greeks={"gamma": value})
            r = p.quality({SYM: parsed()}, {SYM: q}, CLOSE)
            self.assertEqual(r["missing_pct"], {"gamma": 100, "iv": 100})

    def test_snapshot_failure_preserves_volume_and_oi(self):
        api = fake({"option_contracts": [contract()]}, p.Problem("http_403"),
                   {"bars": {SYM: [{"v": 7, "t": "2026-12-22T05:00:00Z"}]}})
        result = p.probe(api, "MU", CLOSE)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["snapshot_error"], "http_403")
        self.assertNotIn("missing_pct", result)
        self.assertEqual(result["volume_asof_counts"], {"2026-12-22": 1})
        self.assertEqual(result["oi_asof_counts"], {"2026-12-21": 1})

    def test_volume_pages_batch_bound_and_actual_date(self):
        t = "2026-12-22T05:00:00Z"
        api = fake({"bars": {SYM: [{"v": 0, "t": t}]}, "next_page_token": "next"},
                   {"bars": {PUT: [{"v": 10, "t": "2026-12-23T00:00:00Z"}]}},
                   {"bars": {}})
        symbols = [SYM, PUT] + ["Z" + str(i) for i in range(99)]
        self.assertEqual(p.volume_probe(api, symbols, CLOSE),
                         {SYM: (0, "2026-12-22"), PUT: (10, "2026-12-22")})
        query = [c.kwargs for c in api.get.call_args_list]
        self.assertEqual([len(q["symbols"].split(",")) for q in query], [100, 100, 1])
        self.assertEqual(query[1]["page_token"], "next")
        self.assertNotIn("page_token", query[2])
        self.assertNotIn("feed", query[0])
        self.assertEqual(query[0]["start"], "2026-12-22T00:00:00-05:00")
        self.assertEqual(query[0]["end"], "2026-12-22T16:15:00-05:00")

    def test_simulated_five_sessions(self):
        for i in range(5):
            r = simulate(i)
            self.assertEqual((r["status"], r["session"], r["ok_symbols"]), ("ok", i + 1, 10))
            self.assertEqual(r["us_date"], CAL[i]["date"])
            self.assertEqual(r["limited"], int(i == 0))
            self.assertEqual(r["results"]["SPY"]["limited"], r["limited"])
            self.assertEqual(sum(x["calls"] for x in r["results"].values()), r["calls"] - 2)
            self.assertEqual(r["results"]["QQQ"]["missing_pct"], {"iv": 20, "gamma": 20})
            self.assertIn("离线模拟", p.summary(r, simulated=True))

    def test_oi_zero_and_missing(self):
        self.assertEqual(p.dated_oi(contract(), START), "2026-12-21")
        for d in (None, "broken", "2026-12-24"):
            self.assertIsNone(p.dated_oi(dict(contract(), open_interest_date=d), START))
        self.assertIsNone(p.dated_oi(dict(contract(), open_interest=None), START))

    def test_exclude_stale_crossed_and_zero(self):
        for s in [snap("2026-12-21T20:59:00Z"), snap("2026-12-22T14:32:00Z"),
                  snap(bid=0), snap(bid=0.95), snap("2026-12-22T16:00:00")]:
            rates = p.quality({SYM: parsed()}, {SYM: s}, CLOSE)["coverage_pct"]
            self.assertEqual((rates["near_close"], rates["iv"], rates["gamma"]), (0, 0, 0))

    def test_missing_contract_in_denominator(self):
        other = p.standard_contract(dict(contract(PUT), open_interest=None), "MU", CLOSE.date())
        r = p.quality({SYM: parsed(), PUT: other}, {SYM: snap()}, CLOSE)
        self.assertEqual(set(r["coverage_pct"].values()), {50})
        self.assertEqual(r["oi_asof_counts"], {"2026-12-21": 1})

    def test_empty_fields(self):
        q = dict(snap(), greeks=None, impliedVolatility=None)
        r = p.quality({SYM: parsed()}, {SYM: q}, CLOSE)["coverage_pct"]
        self.assertEqual((r["gamma"], r["iv"], r["near_close"]), (0, 0, 100))

    def test_probe_pagination_and_private_output(self):
        api = fake({"option_contracts": [contract()], "next_page_token": "abc"},
                   {"option_contracts": [contract(), dict(contract("ADJ"), size="10")]},
                   {"snapshots": {}, "next_page_token": "xyz"}, {"snapshots": {SYM: snap()}},
                   {"bars": {SYM: [{"v": 0, "t": "2026-12-22T05:00:00Z"}]}})
        r = p.probe(api, "MU", CLOSE)
        self.assertEqual((r["contracts"], r["status"]), (1, "ok"))
        self.assertEqual(set(r["coverage_pct"].values()), {100})
        self.assertEqual(api.get.call_args_list[1].kwargs["page_token"], "abc")
        self.assertEqual(api.get.call_args_list[3].kwargs["page_token"], "xyz")
        self.assertEqual(api.get.call_args_list[2].kwargs["feed"], "indicative")
        self.assertNotIn(SYM, json.dumps(r))

    def test_page_loop(self):
        record = {"bars": {}, "next_page_token": "abc"}
        with self.assertRaisesRegex(p.Problem, "bad_page_token"):
            list(p.pages(fake(record, record), "unused", "bars"))

    def test_invalid_response_shapes_and_tokens(self):
        for record in [None, {}, {"bars": []}, {"bars": {}, "next_page_token": False}]:
            with self.assertRaises(p.Problem):
                list(p.pages(fake(record), "unused", "bars"))

    def test_unauthorized_stops_without_losing_coverage_of_statuses(self):
        api = fake(CAL, {"bars": {}}, {"option_contracts": [contract()]}, p.Problem("http_401"))
        with patch.object(p, "SYMBOLS", ["MU", "AMD"]):
            r = p.collect(api, START, NOW, lambda: NOW)
        self.assertEqual(api.get.call_count, 4)
        self.assertEqual(r["results"]["MU"]["status"], "http_401")
        self.assertEqual(r["results"]["AMD"]["status"], "skipped_auth")

    def test_volume_chunk_and_date(self):
        api = fake({"bars": {"1": [{"v": 90, "t": "2026-12-21T05:00:00Z"}]}},
                   {"bars": None})
        self.assertEqual(p.volume_probe(api, list(map(str, range(101))), CLOSE), {})
        self.assertEqual(api.get.call_count, 2)

    def test_bars_forbidden(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {SYM: snap()}},
                   p.Problem("http_403"))
        r = p.probe(api, "MU", CLOSE)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["volume_error"], "http_403")
        self.assertNotIn("daily_volume_bar", r["coverage_pct"])

    def test_tiny_coverage_is_partial(self):
        api = fake({"option_contracts": [contract(), contract(PUT)]},
                   {"snapshots": {SYM: snap()}}, {"snapshots": {}},
                   {"bars": {SYM: [{"v": 7, "t": "2026-12-22T05:00:00Z"}]}})
        result = p.probe(api, "MU", CLOSE)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["snapshot_recheck"], {"requested": 1, "recovered": 0,
                                                      "also_missing_bar_and_oi": 0})

    def test_direct_recheck_only_for_missing_contracts(self):
        api = fake({"option_contracts": [contract(), contract(PUT)]},
                   {"snapshots": {SYM: snap(), PUT: {}}},
                   {"snapshots": {PUT: snap(), SYM: {}, "other": snap()}},
                   {"bars": {SYM: [{"v": 7, "t": "2026-12-22T05:00:00Z"}]}})
        result = p.probe(api, "MU", CLOSE)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["snapshot_recheck"], {"requested": 1, "recovered": 1})
        self.assertEqual(result["coverage_pct"]["snapshot"], 100)
        call = api.get.call_args_list[2]
        self.assertEqual(call.args, (p.DATA + "snapshots",))
        self.assertEqual(call.kwargs, {"symbols": PUT, "feed": "indicative", "limit": 100})

    def test_direct_recheck_is_batched_and_paginated(self):
        symbols = [str(i) for i in range(101)]
        api = fake({"snapshots": {}, "next_page_token": "a"}, {"snapshots": {"0": snap()}},
                   {"snapshots": {}})
        snapshots = {}
        self.assertEqual(p.recheck_snapshots(api, symbols, snapshots), set(symbols))
        self.assertEqual(set(snapshots), {"0"})
        queries = [call.kwargs for call in api.get.call_args_list]
        self.assertEqual([len(q["symbols"].split(",")) for q in queries], [100, 100, 1])
        self.assertEqual(queries[1]["page_token"], "a")
        self.assertNotIn("page_token", queries[2])

    def test_recheck_error_keeps_original_chain(self):
        api = fake({"option_contracts": [contract(), contract(PUT)]},
                   {"snapshots": {SYM: snap()}}, p.Problem("http_403"), {"bars": {}})
        result = p.probe(api, "MU", CLOSE)
        self.assertEqual(result["recheck_error"], "http_403")
        self.assertEqual(result["coverage_pct"]["snapshot"], 50)
        self.assertEqual(result["status"], "partial")

    def test_missing_volume_is_not_zero(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {SYM: snap()}},
                   {"bars": {}})
        self.assertEqual(p.probe(api, "MU", CLOSE)["status"], "partial")

    def test_empty_snapshots(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {}},
                   {"snapshots": {}}, {"bars": {}})
        self.assertEqual(p.probe(api, "MU", CLOSE)["status"], "no_valid_quotes")

    def test_partial_and_continue(self):
        with patch.object(p, "SYMBOLS", ["MU", "AMD"]), patch.object(
                p, "probe", side_effect=[p.Problem("http_403"), {"status": "ok"}]):
            r = p.collect(fake(CAL, {"bars": {}}), START, NOW, lambda: NOW)
        self.assertEqual((r["status"], r["ok_symbols"]), ("partial", 1))
        self.assertTrue(r["before_deadline"])

    def test_deadline(self):
        with patch.object(p, "probe", return_value={"status": "ok"}), \
                patch.object(p, "stock_closes", return_value=dict.fromkeys(p.SYMBOLS, 100)):
            r = p.collect(fake(CAL), START, NOW, lambda: NOW + timedelta(hours=1))
        self.assertEqual((r["before_deadline"], r["status"]), (False, "late"))
        self.assertEqual(r["quality_status"], "ok")
        self.assertFalse(r["accepted"])


class SecurityTest(unittest.TestCase):
    def test_only_approved_read_only_endpoints(self):
        api = p.Client("id", "secret")
        api.open = Mock()
        for url, params in [(p.PAPER + "orders", {}), ("https://other.invalid/", {}),
                            (p.DATA + "snapshots", {"feed": "opra"}),
                            (p.DATA + "snapshots/MU", {"feed": "opra"}),
                            (p.DATA + "snapshots/MU", {})]:
            with self.assertRaisesRegex(p.Problem, "unsupported_endpoint_or_feed"):
                api.get(url, **params)
        api.open.assert_not_called()

    @patch("time.sleep")
    def test_reset_header_and_bounded_retry(self, sleep):
        api = p.Client("id", "secret")
        api.open = Mock(side_effect=[HTTPError("x", 429, "", h, None) for h in
                                     ({"X-RateLimit-Reset": "102"}, {"Retry-After": "120"}, {})])
        with patch("time.time", return_value=100), self.assertRaisesRegex(p.Problem, "http_429"):
            api.get(p.PAPER + "calendar")
        self.assertEqual((api.calls, api.limited, api.retries), (3, 3, 2))
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.4, 3, 0.4, 60, 0.4])

    def test_public_summary_and_logs_only_include_aggregates(self):
        buf = io.StringIO()
        with TemporaryDirectory() as d:
            summary = Path(d) / "summary"
            env = {"APCA_API_KEY_ID": "FAKE_ID", "APCA_API_SECRET_KEY": "FAKE_SECRET",
                   "GITHUB_STEP_SUMMARY": str(summary)}
            report = simulate(0)
            with patch.dict(os.environ, env, clear=True), redirect_stdout(buf), \
                    patch.object(p, "collect", return_value=report):
                self.assertEqual(p.main(), 0)
            output = buf.getvalue() + summary.read_text(encoding="utf-8")
            for private in ("FAKE_ID", "FAKE_SECRET", SYM, PUT, "latestQuote",
                            "strike_price", "impliedVolatility", "open_interest", "https://"):
                self.assertNotIn(private, output)
            self.assertIn("IV 缺失", output)

    def test_no_keys(self):
        buf = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(buf):
            self.assertEqual(p.main(), 1)
        self.assertEqual(json.loads(buf.getvalue())["error"], "missing_paper_keys")

    def test_no_exception_body(self):
        buf = io.StringIO()
        env = {"APCA_API_KEY_ID": "id", "APCA_API_SECRET_KEY": "TESTSECRET"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(p.Client, "get", side_effect=ValueError("TESTSECRET")), redirect_stdout(buf):
            self.assertEqual(p.main(), 1)
        self.assertNotIn("TESTSECRET", buf.getvalue())

    def test_invalid_start_no_request(self):
        buf = io.StringIO()
        with patch.dict(os.environ, {"PILOT_START": "20261222"}, clear=True), \
                patch.object(p.Client, "get") as get, redirect_stdout(buf):
            self.assertEqual(p.main(), 1)
        get.assert_not_called()
        self.assertEqual(json.loads(buf.getvalue())["status"], "failed")

    @patch("time.sleep")
    def test_retry_status(self, _):
        api = p.Client("id", "secret")
        api.open = Mock(side_effect=[HTTPError("x", status, "private", {}, None)
                                     for status in (429, 502, 403)])
        with self.assertRaisesRegex(p.Problem, "^http_403$"):
            api.get(p.PAPER + "calendar")
        self.assertEqual((api.calls, api.limited, api.retries), (3, 1, 2))

    def test_redirect_denied(self):
        self.assertIsNone(p.NoRedirect().redirect_request())
