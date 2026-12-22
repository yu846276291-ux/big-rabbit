import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from src_us_options import pilot as p

START = date(2026, 12, 21)
NOW = datetime(2026, 12, 22, 17, 30, tzinfo=p.ET)
CLOSE = NOW.replace(hour=16, minute=0)
CAL = [{"date": f"2026-12-{i}", "close": "13:00" if i == 24 else "16:00"}
       for i in [21, 22, 23, 24, 28, 29, 30, 31]]
SYM = "MU261231C00100000"


def contract(name=SYM):
    return {"underlying_symbol": "MU", "symbol": name, "size": "100",
            "open_interest": "0", "open_interest_date": "2026-12-21"}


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

    def test_dst(self):
        self.assertEqual(NOW.astimezone(p.CN).hour, 6)
        self.assertEqual(NOW.replace(month=7, hour=18).astimezone(p.CN).hour, 6)


class DataTest(unittest.TestCase):
    def test_oi_zero_and_missing(self):
        self.assertEqual(p.dated_oi(contract(), START), "2026-12-21")
        for d in (None, "broken", "2026-12-24"):
            self.assertIsNone(p.dated_oi(dict(contract(), open_interest_date=d), START))
        self.assertIsNone(p.dated_oi(dict(contract(), open_interest=None), START))

    def test_exclude_stale_crossed_and_zero(self):
        for s in [snap("2026-12-21T20:59:00Z"), snap("2026-12-22T14:32:00Z"),
                  snap(bid=0), snap(bid=0.95), snap("2026-12-22T16:00:00")]:
            rates = p.quality({SYM: contract()}, {SYM: s}, CLOSE)["coverage_pct"]
            self.assertEqual((rates["near_close"], rates["iv"], rates["gamma"]), (0, 0, 0))

    def test_missing_contract_in_denominator(self):
        r = p.quality({SYM: contract(), "X": {}}, {SYM: snap()}, CLOSE)
        self.assertEqual(set(r["coverage_pct"].values()), {50})
        self.assertEqual(r["oi_asof_counts"], {"2026-12-21": 1})

    def test_empty_fields(self):
        q = dict(snap(), greeks=None, impliedVolatility=None)
        r = p.quality({SYM: contract()}, {SYM: q}, CLOSE)["coverage_pct"]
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

    def test_volume_chunk_and_date(self):
        api = fake({"bars": {"1": [{"v": 90, "t": "2026-12-21T05:00:00Z"}]}},
                   {"bars": None})
        self.assertEqual(p.volume_probe(api, list(map(str, range(101))), CLOSE), 0)
        self.assertEqual(api.get.call_count, 2)

    def test_bars_forbidden(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {SYM: snap()}},
                   p.Problem("http_403"))
        r = p.probe(api, "MU", CLOSE)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["volume_error"], "http_403")
        self.assertNotIn("daily_volume_bar", r["coverage_pct"])

    def test_tiny_coverage_is_partial(self):
        api = fake({"option_contracts": [contract(), contract("OTHER")]},
                   {"snapshots": {SYM: snap()}},
                   {"bars": {SYM: [{"v": 7, "t": "2026-12-22T05:00:00Z"}]}})
        self.assertEqual(p.probe(api, "MU", CLOSE)["status"], "partial")

    def test_missing_volume_is_not_zero(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {SYM: snap()}},
                   {"bars": {}})
        self.assertEqual(p.probe(api, "MU", CLOSE)["status"], "partial")

    def test_empty_snapshots(self):
        api = fake({"option_contracts": [contract()]}, {"snapshots": {}}, {"bars": {}})
        self.assertEqual(p.probe(api, "MU", CLOSE)["status"], "no_valid_quotes")

    def test_partial_and_continue(self):
        with patch.object(p, "SYMBOLS", ["MU", "AMD"]), patch.object(
                p, "probe", side_effect=[p.Problem("http_403"), {"status": "ok"}]):
            r = p.collect(fake(CAL), START, NOW, lambda: NOW)
        self.assertEqual((r["status"], r["ok_symbols"]), ("partial", 1))
        self.assertTrue(r["before_deadline"])

    def test_deadline(self):
        with patch.object(p, "probe", side_effect=lambda *_: {"status": "ok"}):
            r = p.collect(fake(CAL), START, NOW, lambda: NOW + timedelta(hours=1))
        self.assertEqual((r["before_deadline"], r["status"]), (False, "partial"))


class SecurityTest(unittest.TestCase):
    def test_no_keys(self):
        buf = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stdout(buf):
            self.assertEqual(p.main(), 1)
        self.assertEqual(json.loads(buf.getvalue())["error"], "missing_paper_keys")

    def test_no_exception_body(self):
        buf = io.StringIO()
        with patch.dict(os.environ, {"APCA_API_KEY_ID": "id", "APCA_API_SECRET_KEY": "TESTSECRET"}), \
             patch.object(p.Client, "get", side_effect=ValueError("TESTSECRET")), redirect_stdout(buf):
            self.assertEqual(p.main(), 1)
        self.assertNotIn("TESTSECRET", buf.getvalue())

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
