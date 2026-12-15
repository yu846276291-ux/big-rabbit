import unittest
import math
import statistics
from test_data import sample
from src_us_technical.indicators import indicators, prepare, week_ends, market
from src_us_technical.data import sessions


class Indicators(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = sessions("2025-07-01", "2026-11-27")
        f = sample(cls.days)
        a = [100 + i * 0.1 + (-1) ** i for i in range(len(f))]
        f["Close"] = f["Open"] = a
        f["High"] = f.Close + 2
        f["Low"] = f.Close - 2
        f.iloc[-1, f.columns.get_loc("Volume")] = 1600
        cls.a = a
        cls.f = f
        cls.x = indicators(f, week_ends(cls.days))

    def test_manual(self):
        x = self.x.iloc[-1]
        self.assertAlmostEqual(x.ma20, statistics.mean(self.a[-20:]))
        self.assertAlmostEqual(x.upper, x.ma20 + 2 * statistics.pstdev(self.a[-20:]))
        self.assertAlmostEqual(x.rvol, 1.6)
        self.assertEqual(x.hi20, max(self.a[-21:-1]) + 2)
        self.assertEqual(x.lo252, min(self.a[-253:-1]) - 2)
        self.assertAlmostEqual(x.slope20, 100 * (x.ma20 / statistics.mean(self.a[-25:-5]) - 1))

    def test_wilder_ema(self):
        def avg(a, n, alpha):
            out = [sum(a[:n]) / n]
            for x in a[n:]:
                out.append(out[-1] + alpha * (x - out[-1]))
            return out

        d = [y - x for x, y in zip(self.a, self.a[1:])]
        gain = avg([max(v, 0) for v in d], 14, 1 / 14)[-1]
        loss = avg([max(-v, 0) for v in d], 14, 1 / 14)[-1]
        x = self.x.iloc[-1]
        self.assertAlmostEqual(x.rsi, 100 * gain / (gain + loss))
        self.assertAlmostEqual(x.atr, avg([4] + [max(4, 2 + abs(v)) for v in d], 14, 1 / 14)[-1])
        dif = [a - b for a, b in zip(avg(self.a, 12, 2 / 13)[14:], avg(self.a, 26, 2 / 27))]
        self.assertAlmostEqual(x.dif, dif[-1])
        self.assertAlmostEqual(x["hist"], dif[-1] - avg(dif, 9, 0.2)[-1])
        self.assertTrue(math.isnan(self.x.iloc[32]["hist"]))

    def test_relative_and_week(self):
        p = prepare({"NVDA": self.f, "QQQ": sample(self.days), "XLK": sample(self.days)}, self.days)
        x = p["NVDA"]
        self.assertAlmostEqual(x.iloc[-1].QQQ20, 100 * (self.a[-1] / self.a[-21] - 1))
        self.assertEqual(x.iloc[-1].week_date, "2026-11-27")
        self.assertEqual(x.iloc[-2].week_date, "2026-11-20")
        self.assertEqual(x.iloc[-1].week_volume, sum(self.f.Volume.iloc[-4:]))
        self.assertEqual(market({})["state"], "unknown")

    def test_gap_zero(self):
        f = sample(self.days)
        f["Volume"] = 0
        f.loc[self.days[-16], "Close"] = float("nan")
        x = indicators(f, week_ends(self.days))
        self.assertTrue(math.isnan(x.iloc[-1].ma20))
        self.assertTrue(math.isnan(x.iloc[-1].rvol))
        self.assertTrue(math.isnan(x.iloc[-1]["hist"]))
        self.assertTrue(math.isnan(x.iloc[100].rsi))
