"""Synthetic end-to-end runs with calendar and SIP history, memory-only Git and public output."""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from src_us_options import archive
from src_us_options import pilot as p
from tests_us_options.simulate import Fixture
from tests_us_options.test_analysis import CLOSE, DAY
from tests_us_options.test_archive import Repository


class Extended(Fixture):
    def __call__(self, request, timeout):
        url = urlsplit(request.full_url)
        args = parse_qs(url.query)
        if url.path.endswith("calendar"):
            self.days = [DAY - timedelta(days=i) for i in range(420, -1, -1)
                         if (DAY - timedelta(days=i)).weekday() < 5]
            start = p.iso_date(args["start"][0])
            data = [{"date": str(d), "close": "16:00"} for d in self.days if start <= d <= DAY]
        elif args.get("adjustment") == ["split"]:
            assert args["end"] == [CLOSE.isoformat()] and args["asof"] == [str(DAY)]
            bars = [{"c": 100 + i % 2, "t": CLOSE.replace(hour=0).replace(year=d.year, month=d.month,
                                                                          day=d.day).isoformat()}
                    for i, d in enumerate(self.days[-61:])]
            data = {"bars": dict.fromkeys(p.SYMBOLS, bars)}
            data["bars"]["IREN"] = [*bars, bars[-1]]
        else:
            return super().__call__(request, timeout)
        return io.BytesIO(json.dumps(data).encode())


@patch("time.sleep", lambda _: None)
def run(study, completed=None):
    api = p.Client("fixture", "fake")
    api.open = Extended(1)
    now = CLOSE + timedelta(hours=1)
    return p.collect(api, None, now, lambda: now, study=study, completed=completed)


class StudyTest(unittest.TestCase):
    def test_conflicting_daily_volumes_are_missing(self):
        api = Mock()
        t = CLOSE.replace(hour=0).isoformat()
        api.get.side_effect = [{"bars": {"test": [{"t": t, "v": 20}]}, "next_page_token": "more"},
                               {"bars": {"test": [{"t": t, "v": 21}]}}]
        self.assertEqual(p.volume_probe(api, ["test"], CLOSE), {})

    def test_one_malformed_symbol_does_not_suppress_other_reports(self):
        from src_us_options import research
        compute = research.compute
        calls = [0]
        def once(*args):
            calls[0] += 1
            if calls[0] == 1:
                raise ValueError("do not expose this")
            return compute(*args)
        with patch.object(research, "compute", side_effect=once):
            report = run(p.Study())
        self.assertEqual(report["research"]["availability"]["calculated"], 9)
        self.assertEqual(report["status"], "research_partial")
        self.assertNotIn("do not expose this", json.dumps(p.public_quality(report)))

    def test_unconfigured_still_recomputes_and_rejects_duplicate_stock(self):
        r = run(p.Study())
        public = p.public_quality(r)
        quality = public["research"]
        self.assertEqual(quality["archive"], "unconfigured")
        self.assertTrue(quality["complete"])
        self.assertEqual(quality["availability"]["rv_60"], 9)
        self.assertEqual(quality["recomputed"]["rv"], 36)
        self.assertNotIn("denominator", json.dumps(public))
        self.assertNotIn("price_range", p.summary(public))

    def test_persistence_and_retry_after_failure(self):
        repo = Repository()
        repo.reject = True
        def collect():
            study = p.Study()
            study.store, study.storage = repo.connect(), "pending"
            return run(study)
        failed = collect()
        self.assertEqual(failed["status"], "archive_failed")
        self.assertEqual(failed["research_status"], "ok")
        self.assertTrue(failed["report_complete"])
        self.assertFalse(failed["archive_complete"])
        self.assertFalse(failed["accepted"])
        self.assertEqual(failed["quality_status"], "ok")
        repo.reject = False
        self.assertEqual(collect()["research"]["archive"], "saved")
        last = collect()
        self.assertEqual((last["reason"], last["calls"]), ("already_collected", 1))
        payload = json.loads(repo.blobs[repo.files[archive.LATEST]])
        self.assertEqual(payload["symbols"]["IREN"]["rv"]["5"]["status"], "unaligned_end")
        self.assertEqual(payload["symbols"]["SPY"]["rv"]["60"]["status"], "ok")
        self.assertIn("跨式", repo.blobs[repo.files[archive.MARKDOWN]].decode())

    def test_partial_not_marked_complete_and_does_not_log_private_payload(self):
        with TemporaryDirectory() as d:
            base = Path(d)
            env = {"APCA_API_KEY_ID": "FAKEKEY", "APCA_API_SECRET_KEY": "FAKESECRET",
                   "OPTIONS_ARCHIVE_TOKEN": "FAKEARCHIVE", "GITHUB_OUTPUT": str(base/"out"),
                   "OPTIONS_REPORT": str(base/"quality"), "GITHUB_STEP_SUMMARY": str(base/"summary")}
            repo = Repository()
            repo.reject = True
            study = p.Study()
            study.store, study.storage = repo.connect(), "pending"
            with patch.dict(os.environ, env, clear=True), patch.object(p, "collect", return_value=run(study)), \
                    redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(p.main(), 1)
            self.assertIn("options-v121-partial", (base/"out").read_text())
            public = stdout.getvalue() + (base/"summary").read_text(encoding="utf-8") + (base/"quality").read_text()
            for key in ("FAKESECRET", "FAKEARCHIVE", "FAKEKEY", "price_range", "call_iv",
                        "provider_minus_model_gap", "261231C", "denominator", "within_pct"):
                self.assertNotIn(key, public)
