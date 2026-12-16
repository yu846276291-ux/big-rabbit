"""Opt-in live contract check. Run with python -m unittest tests_technical.verify_yahoo -v."""

from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from src_us_technical.data import FIELDS, ROOT, validate, yahoo, yf


class LiveYahoo(TestCase):
    def test_stock_and_etf_daily_bars(self):
        day = "2026-12-15"
        names = ["COHR", "SPY", "NVDA"]
        yf.set_tz_cache_location(str(ROOT / "output/verify-yahoo/yf"))
        download = yf.download

        def checked(*args, **kwargs):
            frame = download(*args, **kwargs)
            self.assertIsInstance(frame.columns, pd.MultiIndex)
            self.assertEqual(list(frame.columns.names), ["Ticker", "Price"])
            for symbol in args[0]:
                bars = frame[symbol]
                self.assertTrue(set(FIELDS).issubset(bars))
                self.assertTrue(all(pd.api.types.is_numeric_dtype(bars[k]) for k in FIELDS))
            return frame

        with patch.object(yf, "download", side_effect=checked):
            bars = yahoo(names, "2026-12-14", day, serial=True)
            single = yahoo(names, day, day, serial=True)
        for name in names:
            with self.subTest(symbol=name):
                self.assertEqual(list(single[name].index), [day])
                valid, issues = validate(bars[name], [day], {})
                self.assertFalse(issues)
                for field in ("Close", "Adj Close", "Volume"):
                    self.assertAlmostEqual(valid.at[day, field], single[name].at[day, field], places=3)
