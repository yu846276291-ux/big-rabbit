from unittest import TestCase
from copy import deepcopy
import math
from test_data import sample
from src_us_technical.data import sessions, encode
from src_us_technical.engine import Scanner, clean
from src_us_technical.research import evaluate, folds, aggregate


class Research(TestCase):
    def test_hands(self):
        f = sample(list(range(6)))
        f.loc[1, ["Open", "High", "Low", "Close"]] = [108, 111, 107, 109]
        f.loc[5, ["High", "Low", "Close"]] = [111, 99, 110]
        bars = {"NVDA": f.to_dict("records")}
        r = evaluate(bars, "NVDA", 0, 5, 1, fee=0, slip=0)
        self.assertAlmostEqual(r["raw"], 10)
        self.assertAlmostEqual(r["gross"], 1.85185185)
        self.assertEqual(r["net"], r["gross"])
        self.assertAlmostEqual(r["gap"], 8)
        r = evaluate(bars, "NVDA", 0, 1, 1)
        self.assertAlmostEqual(r["gross"], 100 / 108)
        self.assertAlmostEqual(r["mfe"], 300 / 108)
        self.assertAlmostEqual(r["mae"], -100 / 108)
        self.assertAlmostEqual(r["net"], r["gross"] - 0.12)
        b = evaluate(bars, "NVDA", 0, 1, -1)
        self.assertAlmostEqual(b["mfe"], 100 / 108)
        self.assertAlmostEqual(b["mae"], -300 / 108)
        self.assertEqual(evaluate(bars, "NVDA", 0, 10, 1)["status"], "pending")
        bars["NVDA"][1]["Open"] = float("nan")
        self.assertEqual(evaluate(bars, "NVDA", 0, 1, 1)["status"], "unfilled")
        self.assertEqual(aggregate([])["win_rate"], None)

    def test_exit(self):
        f = sample(list(range(6))).to_dict("records")
        f[3]["Open"] = 91
        r = evaluate({"NVDA": f}, "NVDA", 0, 5, 1, invalid=2)
        self.assertAlmostEqual(r["gross"], 0)
        self.assertAlmostEqual(r["exit_net"], -9.12)

    def test_prefix(self):
        days = sessions("2024-01-02", "2025-03-31")
        h = {s: sample(days) for s in ["NVDA", "AMD", "SPY", "QQQ", "IWM", "XLK", "SMH"]}
        for j, f in enumerate(h.values()):
            f["Close"] = [100 + i * (0.03 if j > 1 else 0.1) + math.sin(i) for i in range(len(days))]
            f["High"] = f.Close + 2
            f["Low"] = f.Close - 2
            f["Open"] = f.Close - 1
        cut = 285

        def run(grid, inputs, st=None):
            scanner = Scanner(inputs, grid, st)
            out = {d["date"]: encode(clean(d)) for d in scanner.run() if d["date"] >= days[255]}
            return out, scanner.state()

        a, st = run(days[:cut], {k: f.iloc[:cut] for k, f in h.items()})
        for f in h.values():
            f.iloc[cut:, :4] *= 3
        b, _ = run(days, h)
        self.assertEqual(a, {k: b[k] for k in a})
        self.assertTrue(any('"confirmed"' in v for v in a.values()))
        resumed, _ = run(days, h, deepcopy(st))
        self.assertEqual(resumed, {k: b[k] for k in b if k not in a})

    def test_purging(self):
        days = sessions("2021-01-01", "2025-12-31")
        records = [
            dict(date=d, maturity=days[i + 10], status="ok", net=1, mae=-2, id=str(i), selected=True)
            for i, d in enumerate(days[:-10])
        ]
        result = folds(days, records)
        self.assertGreater(len(result), 3)
        self.assertTrue(result[-1]["holdout"])
        for f in result:
            self.assertLess(f["last_train_label"], f["test_start"])
            self.assertLessEqual(f["last_test_label"], f["test_end"])
            self.assertGreater(f["purged"], 0)
            self.assertEqual(f["config"], result[0]["config"])

    def test_checkpoint_event_order(self):
        from src_us_technical.data import archive, read
        from src_us_technical.engine import restore
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from test_signals import bar

        days = sessions("2026-12-01", "2026-12-11")
        prices = {"NVDA": sample(days)}
        sc = Scanner(prices, days)
        t = sc.trackers["NVDA"]
        t.step(days[0], bar(), {}, "range")
        t.step(days[1], bar(High=103, Low=91, Close=92, rvol=1.6), {}, "range")
        sc.last = days[1]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json.gz"
            archive(path, clean(sc.state(), "__nan__"))
            copy = Scanner(prices, days, restore(read(path)))

        def step(scanner):
            events = scanner.trackers["NVDA"].step(days[2], bar(Close=92, Low=90, High=93), {}, "range")
            self.assertGreater(len(events), 1)
            return encode(clean(events))

        self.assertEqual(step(sc), step(copy))
