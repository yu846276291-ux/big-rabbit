from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import pandas as pd
from src_us_technical.data import (
    ACTIONS,
    CLOSES,
    D,
    FIELDS,
    UNIVERSE,
    audit,
    coverage,
    collect,
    ready,
    validate,
    sessions,
    symbols,
    split,
    get_prices,
    yahoo,
    yf,
)


def sample(index):
    return pd.DataFrame(
        dict(
            Open=100.0,
            High=102.0,
            Low=98.0,
            Close=100.0,
            Volume=1000.0,
            **{"Adj Close": 99.0, "Dividends": 0.0, "Stock Splits": 0.0},
        ),
        index=index,
    )


def batch(**frames):
    return pd.concat(frames, axis=1, names=["Ticker", "Price"])


class YahooTests(TestCase):
    prev = "2026-12-14"
    day = "2026-12-15"

    def test_sparse_actions_only(self):
        f = sample([self.prev, self.day])
        f.loc[self.day, ACTIONS] = float("nan")
        g, issues = validate(f, list(f.index), {})
        self.assertFalse(issues)
        self.assertEqual(g[ACTIONS].to_numpy().tolist(), [[0, 0], [0, 0]])
        self.assertEqual(g.loc[self.day, FIELDS[:6]].tolist(), f.loc[self.day, FIELDS[:6]].tolist())
        self.assertFalse(split(f.drop(columns="Dividends"), ["NVDA"]))

    def test_actions_preserved_and_malformed_rejected(self):
        f = sample([self.prev, self.day])
        f.loc[self.prev, ACTIONS] = [1.25, float("nan")]
        f.loc[self.day, ACTIONS] = [float("nan"), 0.2]
        g, _ = validate(f, list(f.index), {})
        self.assertEqual(g[ACTIONS].to_numpy().tolist(), [[1.25, 0], [0, 0.2]])
        for field in ACTIONS:
            for value in ("unknown", float("inf"), -1):
                with self.subTest(field=field, value=value):
                    bad = f.astype(object)
                    bad.loc[self.day, field] = value
                    self.assertNotIn(self.day, validate(bad, list(f.index), {})[0].index)

    def test_strict_ohlcv_and_adjusted_close(self):
        for field in FIELDS[:6]:
            for value in (float("nan"), float("inf"), 0):
                with self.subTest(field=field, value=value):
                    f = sample([self.day])
                    f.loc[self.day, field] = value
                    self.assertTrue(validate(f, [self.day], {})[0].empty)
        f = sample([self.day])
        f.loc[self.day, "Close"] = 101
        f.loc[self.day, "Low"] = f.loc[self.day, "Open"] + 0.01
        self.assertTrue(validate(f, [self.day], {})[0].empty)

    def test_single_session_close_recovery(self):
        f = sample([self.prev, self.day])
        f.loc[self.day, CLOSES] = float("nan")
        f.loc[self.day, "Dividends"] = 0.25
        fresh = f.tail(1).copy()
        f.loc[self.day, "Stock Splits"] = float("nan")
        fresh.loc[self.day, CLOSES] = [101.0, 100.25]
        first = batch(COHR=f, SPY=sample([self.prev, self.day]))
        with patch.object(yf, "download", side_effect=[first, batch(COHR=fresh)]) as download:
            bars = yahoo(["SPY", "COHR"], self.prev, self.day)
        self.assertEqual(download.call_args.args[0], ["COHR"])
        self.assertEqual(download.call_args.kwargs["start"], self.day)
        self.assertEqual(str(download.call_args.kwargs["end"]), "2026-12-16")
        self.assertEqual(bars["COHR"].at[self.prev, "Close"], 100)
        self.assertEqual(bars["COHR"].loc[self.day, CLOSES].tolist(), [101, 100.25])
        self.assertEqual(bars["COHR"].at[self.day, "Dividends"], 0.25)
        self.assertEqual(bars["SPY"].at[self.day, "Close"], 100)

    def test_missing_day_and_unverified_replacement(self):
        f = sample([self.prev, self.day])
        f.loc[self.day, "Adj Close"] = float("nan")
        today = sample([self.day])
        for other in (
            sample([self.prev]),
            pd.concat([today, today]),
            today.assign(Volume=1001),
            today.assign(Close=101),
            today.assign(Dividends=0.5),
            today.assign(**{"Adj Close": float("nan")}),
        ):
            with patch.object(yf, "download", side_effect=[batch(SPY=f), batch(SPY=other)]):
                raw = yahoo(["SPY"], self.prev, self.day)["SPY"]
            self.assertNotIn(self.day, validate(raw, [self.day], {})[0].index)
        with patch.object(yf, "download", return_value=batch(SPY=f.head(1))):
            raw = yahoo(["SPY"], self.prev, self.day)["SPY"]
        self.assertNotIn(self.day, raw.index)

    def test_yfinance_multiindex(self):
        # Exercise the pinned library's actual ticker alignment and MultiIndex assembly offline.
        def history(ticker, **kwargs):
            f = sample(pd.to_datetime([self.prev, self.day]))
            if ticker.ticker == "SPY":
                f["Capital Gains"] = 0.0
                return f
            return f.tail(1).assign(Close=101.0)

        with patch.object(yf.Ticker, "history", history):
            raw = yahoo(["SPY", "COHR"], self.prev, self.day)
        self.assertEqual(list(raw["COHR"].index), [self.day])
        self.assertEqual(raw["COHR"].at[self.day, "Close"], 101)
        self.assertEqual(raw["SPY"].at[self.day, "Close"], 100)

    def test_sqlite_lock_and_partial_batch_retry(self):
        calls, delays = [], []

        def download(names, *, start, end, threads, **kwargs):
            calls.append((list(names), threads))
            f = sample(pd.to_datetime(sessions(start, self.day)))
            if len(calls) == 2:
                # yfinance can swallow worker exceptions and return an empty ticker.
                return batch(SPY=f, COHR=f.iloc[:0], QQQ=f.iloc[:0])
            if len(calls) == 3:
                raise sqlite3.OperationalError("database is locked")
            return batch(**{s: f.assign(Close=101.0 if s == "COHR" else 100.0) for s in names})

        with TemporaryDirectory() as t, patch.object(yf, "download", side_effect=download):
            root = Path(t)
            info = collect(root, self.day, ["NVDA", "SPY", "COHR", "QQQ"], sleep=delays.append)
            prices = get_prices(root)
        self.assertEqual(calls[0], (["NVDA"], False))
        self.assertEqual(calls[1], (["SPY", "COHR", "QQQ"], D["threads"]))
        self.assertEqual(calls[2:], [(["COHR", "QQQ"], False)] * 2)
        self.assertEqual(delays, [1, 2])
        self.assertEqual(info["details"]["SPY"]["attempts"], 1)
        self.assertEqual(prices["SPY"].at[self.day, "Close"], 100)
        self.assertEqual(prices["COHR"].at[self.day, "Close"], 101)

    def test_lock_exhaustion_excludes_cached_target(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            with patch.object(yf, "download", return_value=batch(SPY=sample([self.day]))):
                collect(root, self.day, ["SPY"], sleep=lambda _: None)
            with patch.object(yf, "download", side_effect=sqlite3.OperationalError("database is locked")):
                info = collect(root, self.day, ["SPY"], sleep=lambda _: None, refresh=True)
        self.assertEqual(info["details"]["SPY"]["attempts"], D["attempts"])
        self.assertEqual(info["coverage"]["missing"]["SPY"], "collection_failed")


class DataTests(TestCase):
    def test_roster(self):
        self.assertFalse(any(audit().values()))
        self.assertEqual(len(symbols()), 130)
        self.assertEqual(len(UNIVERSE["stocks"]), 90)
        for s, m in UNIVERSE["stocks"].items():
            self.assertTrue(m["chain"] and m["tags"] and m["exchange"] and m["name"])
            self.assertIn(m["sector"], UNIVERSE["sectors"])
            if m["theme"]:
                self.assertIn(m["theme"], UNIVERSE["themes"])
        self.assertEqual(UNIVERSE["stocks"]["ORCL"]["chain"], "云计算")

    def test_calendar(self):
        for day, stamp, status in [
            ("2026-11-26", "22:00", "closed"),
            ("2026-11-27", "18:19", "waiting"),
            ("2026-11-27", "18:20", "ready"),
            ("2026-07-06", "20:20", "ready"),
            ("2026-12-11", "21:19", "waiting"),
        ]:
            self.assertEqual(ready(day, pd.Timestamp(day + "T" + stamp + "Z")), status)

    def test_reject(self):
        days = sessions("2026-12-01", "2026-12-11")
        f = sample(days)
        f.loc[days[3], "High"] = 90
        f.loc[days[4], "Volume"] = 0
        f.loc[days[5], "Close"] = float("inf")
        g, issues = validate(pd.concat([f.iloc[1:], f.iloc[1:2]]), days, {"listed": days[1]})
        self.assertEqual(issues[days[0]], "pre_listing")
        self.assertEqual(issues[days[1]], "duplicate")
        self.assertEqual(len(g), len(days) - 5)
        self.assertEqual(validate(f.drop(days[2]), days, {})[1][days[2]], "pending_verification")

    def test_quality(self):
        self.assertEqual(coverage(set(symbols()) - {"IWM"})["status"], "blocked")
        self.assertEqual(coverage(set(symbols()) - set(list(UNIVERSE["stocks"])[:5]))["status"], "blocked")
        self.assertEqual(coverage(set(symbols()) - {"NEE"})["status"], "partial")

    def test_incremental(self):
        calls = []

        def fetch(names, start, end):
            calls.append(start)
            if len(calls) == 1:
                raise TimeoutError()
            f = sample(sessions(start, end))
            if len(calls) >= 4:
                f.loc[end, "Stock Splits"] = 2
                f.loc[end, "Dividends"] = 1
            return {"P": f}

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for d in ["2026-12-09", "2026-12-10", "2026-12-11"]:
                collect(root, d, ["P"], fetch=fetch, sleep=lambda _: None)
            self.assertGreater(calls[2], calls[1])
            self.assertLess(calls[-1], calls[2])
            p = get_prices(root)["P"]
            self.assertEqual(p.iloc[-1]["Close"], 100.0)
            self.assertEqual(p.iloc[-1]["factor"], 0.99)
            self.assertEqual(p.iloc[-1]["Volume"], 1000.0)
            self.assertEqual(p.iloc[-1]["Dividends"], 1)
            self.assertIn("Open", split(sample(pd.to_datetime(p.index)), ["P"])["P"])

    def test_actual_session_not_forward_filled(self):
        days = sessions("2026-12-01", "2026-12-11")
        f = sample(days[:-1])
        g, bad = validate(f, days, {})
        self.assertNotIn(days[-1], g.index)
        self.assertEqual(bad[days[-1]], "pending_verification")
        self.assertEqual(validate(f, days, {"halted": [[days[-1], days[-1]]]})[1][days[-1]], "suspended")
        self.assertEqual(coverage(set(symbols()) - set(list(UNIVERSE["stocks"])[:4]))["status"], "partial")
