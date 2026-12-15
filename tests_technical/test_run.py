from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import yaml
from test_data import sample
from src_us_technical.data import ROOT, symbols, sessions, ET, read
from src_us_technical.main import process, latest, target_date, forward, main


class RunChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = sessions("2026-10-01", "2026-12-11")
        cls.f = sample(cls.days)
        cls.prices = {s: cls.f for s in symbols()}

    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.dest = self.root / "preview"

    def run_one(self, p=None, n=-1, start=None):
        return process(
            self.root, self.dest, p or self.prices, self.days[: len(self.days) + n + 1], start or self.days[n]
        )

    def test_idempotent_and_partial(self):
        d = self.run_one({s: x for s, x in self.prices.items() if s != "NVDA"})
        self.assertEqual(d["status"], "partial")
        d = self.run_one()
        self.assertEqual(d["status"], "complete")
        saved = {p.name: p.read_bytes() for p in self.dest.iterdir()}
        same = self.run_one()
        self.assertEqual(d["run_id"], same["run_id"])
        self.assertEqual(saved, {p.name: p.read_bytes() for p in self.dest.iterdir()})
        old = self.run_one(n=-2)
        self.assertLess(old["as_of_et"], latest(self.dest)["as_of_et"])
        self.assertEqual(saved, {p.name: p.read_bytes() for p in self.dest.iterdir()})
        with self.assertRaises(ValueError):
            self.run_one({s: x for s, x in self.prices.items() if s != "SPY"})
        self.assertEqual(saved, {p.name: p.read_bytes() for p in self.dest.iterdir()})
        self.assertTrue(list((self.root / "errors").glob("*.json")))

    def test_recovery_and_fresh(self):
        self.run_one(n=-3)
        d = self.run_one(start=self.days[-2])
        for day in self.days[-3:]:
            self.assertTrue((self.root / "daily" / day / "current.json").exists())
        other = self.root / "fresh"
        copy = process(other, other / "preview", self.prices, self.days, self.days[-1])
        for k in ["run_id", "opportunities", "changes", "ranking", "ai_candidates"]:
            self.assertEqual(copy[k], d[k])

    def test_schedule(self):
        self.assertEqual(target_date(datetime(2026, 12, 12, 0, 15, tzinfo=ET), True), "2026-12-11")
        self.assertEqual(target_date(datetime(2026, 12, 11, 17, 0, tzinfo=ET), True), "2026-12-11")
        self.assertEqual(main(["--date", "2026-11-26", "--offline", "--dry-run"]), 0)
        self.assertFalse((self.root / "source.json").exists())

    def test_forward_maturity(self):
        t = dict(symbol="NVDA", id="n", date=self.days[-2], direction=1, phase="confirm")
        forward(self.root, self.prices, self.days[:-1], [t], {})
        forward(self.root, self.prices, self.days, [], {})
        forward(self.root, self.prices, self.days, [], {})
        labels = read(self.root / "forward/labels.json.gz")
        self.assertEqual(len(labels), 1)
        self.assertEqual(next(iter(labels.values()))["status"], "ok")

    def test_workflow(self):
        text = (ROOT / ".github/workflows/us_technical_radar.yml").read_text(encoding="utf8")
        flow = yaml.safe_load(text)
        self.assertEqual(flow["permissions"]["contents"], "read")
        self.assertNotIn("SMTP", text)
        self.assertIn("github.event_name != 'pull_request'", flow["jobs"]["production"]["if"])
        self.assertIn("refs/heads/main", flow["jobs"]["production"]["if"])
        self.assertIn("35 21 * * 1-5", text)
        self.assertIn("45 22 * * 1-5", text)

    def test_fingerprint_basis(self):
        from src_us_technical.main import fingerprints

        x = self.f.copy()
        a = fingerprints({"NVDA": x}, self.days)
        x["Adj Close"] += 0.0001
        self.assertEqual(a, fingerprints({"NVDA": x}, self.days))
        x.loc[self.days[-1], "Close"] += 0.01
        b = fingerprints({"NVDA": x}, self.days)
        self.assertEqual(a[self.days[-2]], b[self.days[-2]])
        self.assertNotEqual(a[self.days[-1]], b[self.days[-1]])

    def test_complete_second_trigger_skips_source(self):
        from unittest.mock import patch
        from src_us_technical.data import CONFIG_HASH

        marker = {"as_of_et": "2026-12-11", "status": "complete", "config_hash": CONFIG_HASH}
        with (
            patch("src_us_technical.main.ROOT", self.root),
            patch("src_us_technical.main.latest", return_value=marker),
            patch("src_us_technical.main.target_date", return_value="2026-12-11"),
            patch("src_us_technical.main.ready", return_value="ready"),
            patch("src_us_technical.main.validate_bundle") as verify,
            patch("src_us_technical.main.collect") as fetch,
        ):
            for ext in ("json", "md", "html"):
                (self.root / f"us_technical_latest.{ext}").write_text("sample")
            self.assertEqual(main(["--scheduled"]), 0)
            verify.assert_called_once()
            fetch.assert_not_called()
