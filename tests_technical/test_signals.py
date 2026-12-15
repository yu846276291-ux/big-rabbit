import unittest
from copy import deepcopy
from src_us_technical.signals import Tracker, platform, pivots
from src_us_technical.indicators import NAN


def bar(**kw):
    return (
        dict(
            Open=101.0,
            High=102.0,
            Low=100.0,
            Close=101.0,
            ma20=100.0,
            ma50=96.0,
            ma200=92.0,
            slope20=1.0,
            slope50=1.0,
            QQQ20=2.0,
            sector20=1.0,
            QQQ5=-1.0,
            sector5=1.0,
            outdays=3.0,
            rvol=0.9,
            A=2.0,
            rsi=55.0,
            hist_delta=0.1,
            dif=1.0,
            hi20=110.0,
            hi55=115.0,
            lo20=93.0,
            lo55=90.0,
            hi252=120.0,
            lo252=80.0,
            squeeze=0,
            width=0.1,
            width_cut=0.08,
            upper=105.0,
            lower=95.0,
            trend20=1.0,
            trend50=1.0,
            dist20=0.5,
        )
        | kw
    )


def step(t, j, **kw):
    return {e["key"]: e for e in t.step(f"2026-01-{j:02d}", bar(**kw), {}, "range")}


class Signals(unittest.TestCase):
    def setUp(self):
        self.t = Tracker("NVDA")
        step(self.t, 1, Low=104, High=107, Close=106)

    def test_touch_and_freeze(self):
        a = step(self.t, 2, Close=99, High=103, Low=98)["A"]
        self.assertEqual(a["state"], "candidate")
        self.assertTrue(a["ref"]["dry"])
        self.assertEqual(step(self.t, 3, High=101, Low=99, Close=100, sector20=-1)["A"]["ref"]["high"], 103)
        a = step(self.t, 4, High=105, Close=104, sector20=-1)["A"]
        self.assertEqual(a["state"], "confirmed")
        self.assertEqual(a["ref"]["day"], "2026-01-02")
        self.assertEqual(a["confirm_day"], "2026-01-04")

    def test_first_day_and_flat(self):
        self.assertEqual(step(self.t, 2)["A"]["state"], "confirmed")
        t = Tracker("NVDA")
        step(t, 1, sector20=0)
        self.assertNotIn("A", step(t, 2))
        self.assertEqual(step(t, 3, High=101, Low=101)["A"]["state"], "candidate")

    def test_breakout(self):
        x = step(self.t, 2, hi20=100, hi55=100, High=104, Close=103, rvol=1.6)
        for k in ["B20", "B55"]:
            self.assertEqual(x[k]["state"], "confirmed")
            self.assertFalse(x[k]["ref"]["platform"])
        self.assertEqual(step(self.t, 3, Low=99, Close=101)["B20"]["subtype"], "retest")
        self.assertEqual(step(self.t, 4, Close=98)["B20"]["state"], "invalid")
        t = Tracker("NVDA")
        self.assertNotEqual(step(t, 1, hi20=100, High=104, Close=100, rvol=1.6)["B20"]["state"], "confirmed")
        self.assertEqual(step(t, 2, hi20=100, Close=103, rvol=1.49)["B20"]["subtype"], "low_volume")

    def test_box(self):
        h = [bar(High=98, Low=95) for _ in range(20)]
        h[0]["High"] = h[3]["High"] = 100
        self.assertTrue(platform(h, 20, 100, 2))
        h[3]["High"] = 98
        self.assertFalse(platform(h, 20, 100, 2))

    def test_squeeze(self):
        self.assertNotIn("C", step(self.t, 2, squeeze=NAN))
        self.assertEqual(step(self.t, 3, squeeze=1)["C"]["direction"], 0)
        self.assertEqual(step(self.t, 4, width=0.2, Close=106, rvol=1.19)["C"]["state"], "candidate")
        self.assertEqual(step(self.t, 5, width=0.3, Close=94, rvol=1.2)["C"]["direction"], -1)

    def test_divergence_delay(self):
        t = Tracker("NVDA")
        for i in range(1, 11):
            x = step(t, i, Low=94 if i == 3 else 92 if i == 8 else 98, rsi=35 if i == 3 else 38, High=104)
            if i < 10:
                self.assertNotIn("D", x)
        self.assertEqual(x["D"]["ref"]["pivot_day"], "2026-01-08")
        self.assertEqual(x["D"]["known"], "2026-01-10")
        self.assertEqual(step(t, 11, Close=105)["D"]["state"], "confirmed")
        self.assertFalse(pivots([bar()] * 5, 1))

    def test_strength_risk(self):
        self.assertNotIn("E", step(self.t, 2, QQQ5=1, outdays=2))
        self.assertIn("E", step(self.t, 3, QQQ5=1))
        x = step(self.t, 4, Close=91, Low=90, rvol=1.5)
        self.assertIn("F:break50", x)
        self.assertIn("F:break20", x)
        self.assertIn("F:drop", x)
        self.assertEqual(x["A"]["state"], "invalid")
        self.assertIn("F:rebound20", step(self.t, 5, High=93, Low=89, Close=90))
        self.assertNotIn("F:drop", step(Tracker("NVDA"), 1, Close=90))

    def test_independent_and_resume(self):
        t = Tracker("NVDA")
        ids = set()
        for j in range(1, 6):
            ids.add(step(t, j, squeeze=1)["C"]["id"])
        copy = Tracker("NVDA", deepcopy(t.state))
        for z in (t, copy):
            x = step(z, 6, Close=92, width=0.2, rvol=1.3)["C"]
            self.assertEqual(x["state"], "confirmed")
            self.assertEqual(len(x["history"]), 6)
        self.assertEqual(len(ids), 1)
        self.assertEqual(copy.state, t.state)

    def test_missing_not_failure(self):
        a = step(self.t, 2)["A"]
        self.assertIn(
            a["id"],
            [x["id"] for x in self.t.step("2026-01-03", None, {}, "range") if x["state"] == "pending"],
        )

    def test_sixth_day_failure(self):
        t = Tracker("NVDA")
        for i in range(1, 11):
            x = step(t, i, Low=94 if i == 3 else 92 if i == 8 else 98, rsi=35 if i == 3 else 38, High=104)
        ids = [x["D"]["id"]]
        for i in range(11, 15):
            ids.append(step(t, i)["D"]["id"])
        e = step(t, 15, Low=89, Close=90)["D"]
        self.assertEqual(set(ids), {e["id"]})
        self.assertEqual([s for _, s in e["history"]], ["candidate"] * 5 + ["invalid"])
        self.assertEqual(e["invalid_day"], "2026-01-15")

    def test_mirror_and_conflict(self):
        t = Tracker("NVDA")
        for i in range(1, 11):
            x = step(t, i, High=106 if i == 3 else 108 if i == 8 else 104, rsi=65 if i == 3 else 62, Low=97)
        self.assertEqual(x["F:top"]["state"], "candidate")
        self.assertEqual(step(t, 11, Close=96)["F:top"]["state"], "confirmed")
        t = Tracker("NVDA")
        step(t, 1, squeeze=1)
        x = step(t, 2, width=0.2, Close=94, lower=93, rvol=1.5, QQQ5=1)
        self.assertTrue(x["E"]["conflict"])
        self.assertIn("F:middle", x)

    def test_release(self):
        x = step(self.t, 2, rvol=1.5, Close=103, High=110, hi20=110)
        self.assertNotIn("F:stall", x)
        x = step(self.t, 3, rvol=1.5, Close=103, High=110, hi20=110)
        self.assertIn("F:stall", x)
        for i in range(4, 7):
            x = step(self.t, i)
        self.assertEqual(x["F:stall"]["state"], "released")

    def test_risk_boundaries(self):
        self.assertNotIn("F:break50", step(self.t, 2, Close=95, Low=94, rvol=1.5))
        t = Tracker("NVDA")
        step(t, 1)
        r = step(t, 2, Close=98, Low=97, rvol=1.5, slope20=-1)
        self.assertIn("F:drop", r)
        self.assertIn("F:reject", r)
        self.assertNotIn("F:decay", r)
        self.assertIn("F:decay", step(t, 3, slope20=-1, slope50=-1, Close=90, Low=89, ma50=103))

    def test_no_breakout_at_equal_line_and_timeout(self):
        t = Tracker("NVDA")
        e = step(t, 1, hi20=101, rvol=2)["B20"]
        self.assertEqual(e["subtype"], "intraday")
        self.assertIsNone(e["confirm_day"])
        for i in range(2, 8):
            x = step(t, i, hi20=101, rvol=2)
        self.assertEqual(x["B20"]["state"], "expired")
