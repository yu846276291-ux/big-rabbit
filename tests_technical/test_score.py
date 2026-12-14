import unittest
from test_signals import bar, step
from src_us_technical.signals import Tracker
from src_us_technical.scoring import score, select, band
from src_us_technical.indicators import NAN


def setup(s="NVDA", **kw):
    t = Tracker(s)
    step(t, 1, High=105, Low=103, Close=104)
    r = bar(**kw)
    events = list(step(t, 2, **kw).values())
    return score(s, r, events, {})


class Ranking(unittest.TestCase):
    def test_priorities(self):
        healthy = setup()
        self.assertEqual(healthy["trend"], 100)
        self.assertEqual(healthy["opportunity"], 92)
        self.assertEqual(healthy["risk"], 0)
        self.assertEqual(select({"NVDA": healthy})["focus"], ["NVDA"])
        far = setup(High=106, Close=105)
        self.assertIn("away", far["excluded"])
        self.assertEqual(far["trend"], 100)
        self.assertFalse(select({"NVDA": far})["focus"])
        broken = setup(High=103, Open=102, Low=91, Close=92, rvol=2)
        self.assertTrue(broken["veto"])
        self.assertEqual(broken["risk"], 100)
        self.assertEqual(select({"NVDA": broken})["alerts"], ["NVDA"])
        middle = setup(High=103, Open=102, Low=97, Close=98, rvol=1.5)
        self.assertIn("middle", middle["risk_parts"])
        self.assertNotIn("NVDA", select({"NVDA": middle})["focus"])

    def test_exact_boundaries(self):
        self.assertEqual(
            [band(v) for v in (59.99, 60, 69.9999, 70, 79.9999, 80)],
            ["low", "observe", "observe", "candidate", "candidate", "focus"],
        )
        self.assertEqual(setup(rvol=0.9001)["opportunity"], 77)
        missing = setup(ma200=NAN)
        self.assertEqual(missing["trend"], 80)
        self.assertTrue(missing["missing"])
        self.assertIsNone(missing["raw"]["trend"])
        self.assertTrue(missing["excluded"])

    def test_limits_and_ties(self):
        names = "NVDA AMD AVGO MRVL QCOM ORCL AMZN MSFT CAT COST WMT".split()
        rows = {s: setup(s) for s in names}
        q = select(rows)
        self.assertEqual(q["focus"], ["AMD", "AMZN", "AVGO", "CAT", "COST"])
        self.assertIn("chain_cap", rows["NVDA"]["excluded"])
        self.assertLessEqual(len(set(q["ai"])), 10)
        self.assertEqual(len(q["ai"]), len(set(q["ai"])))
        self.assertEqual(len(q["rank"]), len(names))
        self.assertEqual(select({})["focus"], [])

    def test_pattern_caps(self):
        x = setup(hi20=100, hi55=100, rvol=1.6, QQQ5=1)
        self.assertEqual(x["main"], "B20")
        self.assertEqual(x["opportunity"], 100)
        self.assertEqual(len(x["patterns"]), 3)
        self.assertEqual(x["patterns"]["A"]["parts"]["volume"], 0)
        self.assertEqual(x["patterns"]["B20"]["parts"]["volume"], 15)
        self.assertEqual(sum(x["patterns"]["B20"]["parts"].values()), 100)

    def test_neutral_not_away(self):
        x = setup(squeeze=1, Open=97, High=98, Low=95, Close=96)
        self.assertEqual(x["main"], "C")
        self.assertNotIn("away", x["excluded"])
        self.assertIn("waiting", x["excluded"])
