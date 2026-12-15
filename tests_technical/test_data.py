from unittest import TestCase
from pathlib import Path
from tempfile import TemporaryDirectory
import pandas as pd
from src_us_technical.data import (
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
