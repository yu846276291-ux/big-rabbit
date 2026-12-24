from datetime import date
from importlib.util import find_spec
from unittest import SkipTest, TestCase
from unittest.mock import patch

if not all(find_spec(dep) for dep in ("yfinance", "pandas_market_calendars")):
    raise SkipTest("美股测试使用独立的 requirements-us.txt")

import pandas as pd

from src_us import collector
from src_us.recovery import History, archived


class RestoreTests(TestCase):
    days = [date(2026, 12, d) for d in (21, 22, 23)]

    def test_missing_session_and_empty_row(self):
        a, b, c = self.days
        for keep in (False, True):
            f = pd.DataFrame({"Close": [731.48, 734.44], "Volume": [100, 200]}, index=[a, c])
            if keep:
                f.loc[b] = [float("nan"), 0]
            with patch.object(collector.yf, "download", return_value=f):
                result = collector.download(["SPY"], self.days)["SPY"]
            self.assertEqual(result.loc[b].tolist(), list(archived(b)["SPY"]))
            self.assertEqual(result.at[c, "Close"], 734.44)

    def test_no_stale_or_conflicting_data(self):
        a, b, c = self.days
        f = pd.DataFrame({"Close": [365.74, 367.22], "Volume": [100, 200]}, index=[a, c])
        self.assertNotIn(b, History(self.days).restore("SPY", f).index)
        f.at[a, "Close"] = 731.48
        self.assertNotIn(b, History([a, b]).restore("SPY", f.head(1)).index)
        f.loc[b] = [750, 0]
        self.assertEqual(History(self.days).restore("SPY", f).at[b, "Close"], 750)
