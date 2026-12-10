from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from equity_quality import compare, limit_side, retain_checks, sample
from equity_store import read_day as read_equity, write_day
from equity_indicators import indicators


class QualityTests(unittest.TestCase):
    def test_retained_live_reference_keeps_its_source_and_observation_time(self):
        row = dict(code="600000", close=10, pct_chg=1, amount=1e8, volume=1e7)
        live = dict(source="腾讯", collected_at="2026-12-09T17:00:00+08:00",
                    checks=[compare(row, row)], errors=[])
        historical = dict(source="新浪", collected_at="2026-12-10T01:00:00+08:00",
                          checks=[compare(row, {"close": 10})], errors=[])
        result = retain_checks(live, historical)
        self.assertEqual((result["source"], result["collected_at"]), (live["source"], live["collected_at"]))
        self.assertEqual(result["full"], 1)

    def test_enrichment_keeps_original_and_rejects_unknown_hash(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = "2026-12-08"
            row = dict(code="000001", date=day, close=11, turnover_rate=None)
            meta = dict(date=day, indices={"932000": None})
            original = write_day(root, meta, [row])[2]
            new = write_day(root, meta, [dict(row, turnover_rate=2.3)])[2]
            self.assertNotEqual(original, new)
            self.assertEqual(read_equity(root, day)[2], new)
            self.assertIsNone(read_equity(root, day, original)[1][0]["turnover_rate"])
            self.assertEqual(read_equity(root, day, new)[1][0]["turnover_rate"], 2.3)
            self.assertEqual(write_day(root, meta, [row])[2], new)
            with self.assertRaises(ValueError):
                read_equity(root, day, "0" * 64)

    def test_sample_and_missing_comparisons(self):
        rows = [
            dict(
                code=str(i),
                exchange=["sh", "sz", "bj"][i % 3],
                pct_chg=i - 45,
                close=10,
                status="traded",
                volume=50000,
                amount=100000 + i,
                upper_limit=10 if i == 99 else None,
                lower_limit=None,
            )
            for i in range(100)
        ]
        chosen = sample(rows, "2026-12-08", {"55"})
        self.assertEqual(chosen, sample(list(reversed(rows)), "2026-12-08", {"55"}))
        self.assertEqual(len(chosen), 64)
        self.assertTrue({"55", "99", "0"} <= {r["code"] for r in chosen})
        self.assertEqual({r["exchange"] for r in chosen}, {"sh", "sz", "bj"})
        self.assertEqual(limit_side(rows[-1]), "upper_limit")
        self.assertIsNone(limit_side(dict(rows[-1], status="no_trade")))
        self.assertEqual(compare(rows[0], {})["status"], "unverified")
        self.assertEqual(compare(rows[0], {"close": 11})["failed"], ["close"])

    def test_hash_resume_duplicate_and_regression(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = "2026-12-08"
            meta = dict(date=day, indices={})
            rows = [dict(code="000001", date=day, close=11)]
            _, _, sha = write_day(root, meta, rows)
            self.assertEqual(read_equity(root, day)[2], sha)
            self.assertEqual(write_day(root, meta, rows)[2], sha)
            with self.assertRaises(ValueError):
                write_day(root, meta, rows + rows)
            with self.assertRaises(ValueError):
                write_day(root, meta, [dict(rows[0], close=None)])
            self.assertEqual(read_equity(root, day)[2], sha)
            file = next(root.rglob("*.gz"))
            file.write_bytes(file.read_bytes()[:-5])
            with self.assertRaises((OSError, EOFError)):
                read_equity(root, day)


class IndicatorTests(unittest.TestCase):
    def test_ex_date_previous_volume_and_missing_sessions(self):
        ds = list(range(65))

        def frame(x):
            return pd.DataFrame({"X": x}, index=ds, dtype=float)

        c = frame([100] * 40 + [50] * 25)
        v = frame([100] * 64 + [300])
        data = dict(close=c, high=c, low=c, volume=v, pct_chg=frame([0] * 65))
        values = indicators(data)
        self.assertAlmostEqual(values["ma60"].iloc[-1, 0], 50)
        self.assertEqual(values["pct_20d"].iloc[-1, 0], 0)
        self.assertEqual(values["rvol20"].iloc[-1, 0], 3)
        self.assertTrue(pd.isna(values["ma60"].iloc[58, 0]))
        v.iloc[60] = 0
        data["pct_chg"].iloc[60] = None
        c.iloc[60] = None
        x = indicators(data)
        self.assertTrue(pd.isna(x["ma20"].iloc[-1, 0]))
        self.assertTrue(pd.isna(x["rvol20"].iloc[-1, 0]))
        self.assertTrue(pd.isna(x["pct_5d"].iloc[-1, 0]))
        self.assertEqual(x["pct_3d"].iloc[-1, 0], 0)
