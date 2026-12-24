from unittest import TestCase
import pandas as pd
from src_us_technical.data import (
    FIELDS, ROOT, recover_history, session_backups, session_cache, symbols, validate,
)


class SessionRecovery(TestCase):
    days = ["2026-12-21", "2026-12-22", "2026-12-23"]

    def test_checked_snapshot(self):
        a, b, c = self.days
        backups = session_backups(ROOT, self.days)
        item, quotes, _, base = backups[b]
        self.assertEqual(set(item["bars"]), set(symbols()))
        for s in symbols():
            close = base[s][0]
            raw = pd.DataFrame([[close] * 4 + [100, close, 0, 0]] * 2, columns=FIELDS, index=[a, c])
            frame, used = recover_history(s, raw, backups)
            self.assertEqual(used[b], "Stock Analysis")
            self.assertFalse(validate(frame, self.days, {})[1])
            self.assertAlmostEqual(frame.at[b, "Close"], quotes[s][0], delta=.0051)
            self.assertLess(abs(frame.at[b, "Volume"] / quotes[s][1] - 1), .15)
        self.assertEqual(item["bars"]["KWEB"][6], .0112)

    def test_guards_and_cache(self):
        a, b, c = self.days
        backups = session_backups(ROOT, self.days)
        row = [731, 733, 728, 731.48, 100, 731.48, 0, 0]
        f = pd.DataFrame([row, row], columns=FIELDS, index=[a, c])
        self.assertFalse(recover_history("SPY", f.head(1), backups)[1])
        self.assertFalse(recover_history("SPY", f.assign(Close=360.), backups)[1])
        restored, used = recover_history("SPY", f, backups)
        cache = session_cache({"SPY": restored}, self.days, {"details": {"SPY": {"recovered": used}}})
        self.assertEqual(set(cache), {b, c})
        self.assertEqual(cache[b]["bars"]["SPY"][3], 728.7)
        f.loc[b] = row
        self.assertFalse(recover_history("SPY", f, backups)[1])
        f.loc[b, "Close"] = float("nan")
        self.assertFalse(recover_history("SPY", f, backups)[1])
        self.assertNotIn(b, session_backups(ROOT, [a, b]))
