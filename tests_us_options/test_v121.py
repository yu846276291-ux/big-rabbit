"""Regression coverage for the V1.2.1 audit. All prices and Git objects are synthetic."""
import json
import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from src_us_options import archive as a
from src_us_options import history, research
from src_us_options import pilot as p
from tests_us_options.test_analysis import CLOSE, DAY
from tests_us_options.test_archive import Repository
from tests_us_options.test_pilot import SYM, contract, fake, snap
from tests_us_options.test_research import SESSIONS, compute, pair
from tests_us_options.test_study import Extended, run

DATE = str(DAY)
PREVIOUS = str(DAY - timedelta(days=1))


def configured(repo):
    study = p.Study()
    study.store, study.storage = repo.connect(), "pending"
    return study


def legacy(repo, *, complete=True):
    """Build a real 1.2-shaped tree, including the bug where partial replaced latest."""
    repo.write(DATE)
    index = repo.read(a.INDEX)
    index["schema"] = "1.2"
    del index["partial"]
    for day, record in index["reports"].items():
        doc = {"schema": "1.2", "us_date": day, "status": "ok"}
        repo.put(a.snapshot(day), doc)
        record.update(sha256=a.digest(a.encode(doc)), oid=repo.files[a.snapshot(day)])
        del record["version"]
    repo.files[a.LATEST] = repo.files[a.snapshot(DATE)]
    index["reports"][DATE]["complete"] = complete
    repo.put(a.INDEX, index)


class GuardTests(unittest.TestCase):
    def test_quality_only_skip_then_first_configuration_then_private_skip(self):
        marker = Mock(return_value=True)
        first = run(p.Study(), marker)
        self.assertEqual((first["calls"], first["dedup_source"]), (1, "quality_artifact"))
        self.assertFalse(first["archive_complete"])
        marker.assert_called_once_with(DAY)
        marker.reset_mock()
        repo = Repository()
        r = run(configured(repo), marker)
        self.assertTrue(r["archive_complete"])
        self.assertEqual(r["archive_status"], "saved")
        self.assertEqual(repo.read(a.LATEST)["schema"], "1.2.1")
        duplicate = run(configured(repo), marker)
        self.assertEqual((duplicate["calls"], duplicate["dedup_source"]), (1, "private_archive"))
        self.assertEqual(repo.writes, 3)
        marker.assert_not_called()

    def test_complete_older_version_is_not_current(self):
        repo = Repository()
        legacy(repo)
        marker = Mock(side_effect=AssertionError("private guard should not call Actions"))
        response = run(configured(repo), marker)
        self.assertEqual(response["archive_status"], "saved")
        self.assertEqual(repo.read(a.INDEX)["reports"][DATE]["version"], a.VERSION)
        self.assertTrue(repo.connect().open(DATE))
        self.assertEqual(repo.read(a.LATEST)["us_date"], DATE)

    def test_unavailable_private_storage_never_falls_back_or_writes(self):
        repo = Repository()
        repo.info["private"] = False
        marker = Mock(return_value=True)
        r = run(configured(repo), marker)
        marker.assert_not_called()
        self.assertEqual(r["archive_status"], "unavailable")
        self.assertEqual(r["status"], "archive_failed")
        self.assertFalse(r["archive_complete"])
        self.assertTrue(r["report_complete"])
        self.assertFalse(r["research"]["complete"])
        self.assertEqual(repo.writes, 0)

    def test_broken_month_cannot_skip_or_overwrite(self):
        repo = Repository()
        repo.write(DATE)
        repo.blobs[repo.files[a.month_path(DATE[:7])]] = b"corrupt"
        result = run(configured(repo), Mock(return_value=True))
        self.assertEqual(result["archive_status"], "unavailable")
        self.assertEqual(repo.writes, 3)

    def test_retry_reopens_after_lost_response_or_failed_write(self):
        repo = Repository()
        study = configured(repo)
        repo.reject = True
        self.assertEqual(run(study)["status"], "archive_failed")
        repo.reject = False
        self.assertTrue(run(study)["archive_complete"])
        writes = repo.writes
        self.assertEqual(run(study)["dedup_source"], "private_archive")
        self.assertEqual(repo.writes, writes)

    def test_contradictory_index_cannot_prove_success(self):
        repo = Repository()
        repo.write(DATE)
        bad = dict(repo.read(a.LATEST), status="partial", complete=False)
        for path in (a.LATEST, a.snapshot(DATE)):
            repo.put(path, bad)
        index = repo.read(a.INDEX)
        index["reports"][DATE].update(sha256=a.digest(a.encode(bad)), oid=repo.files[a.LATEST])
        repo.put(a.INDEX, index)
        with self.assertRaises(a.ArchiveError):
            repo.connect().open(DATE)


class PartialTests(unittest.TestCase):
    def fail_one(self, repo):
        original = research.compute
        def fail(rows, *args):
            if rows[0].iv is not None and not getattr(fail, "failed", False):
                fail.failed = True
                raise ValueError("private error, never log")
            return original(rows, *args)
        with patch.object(research, "compute", side_effect=fail):
            return run(configured(repo), Mock(return_value=True))

    def test_partial_is_diagnostic_only_then_recovers(self):
        repo = Repository()
        repo.write(PREVIOUS)
        original = repo.files.copy()
        r = self.fail_one(repo)
        self.assertEqual(r["status"], "research_partial")
        self.assertFalse(r["accepted"])
        self.assertEqual((r["quality_status"], r["research_status"], r["archive_status"]),
                         ("ok", "partial", "saved_partial"))
        self.assertFalse(r["archive_complete"] or r["report_complete"])
        for path in (a.LATEST, a.MARKDOWN, a.month_path(DATE[:7]), a.snapshot(PREVIOUS)):
            self.assertEqual(repo.files[path], original[path])
        self.assertNotIn(a.snapshot(DATE), repo.files)
        doc = repo.read(a.diagnostic(DATE))
        self.assertEqual((doc["status"], doc["complete"], doc["archive_complete"]), ("partial", False, False))
        self.assertEqual((doc["quality_status"], doc["research_status"], doc["archive_status"]),
                         ("ok", "partial", "saved_partial"))
        self.assertEqual(doc["errors"], {"calculation": 1})
        self.assertEqual(doc["symbols"]["SPY"]["status"], "calculation_failed")
        self.assertIn("不完整", repo.blobs[repo.files[a.diagnostic(DATE, "md")]].decode())
        self.assertNotIn("private error", json.dumps(doc))
        self.assertNotIn(DATE, repo.read(a.month_path(DATE[:7])))
        retry = run(configured(repo), Mock(return_value=True))
        self.assertEqual(retry["archive_status"], "saved")
        self.assertTrue(a.is_complete(repo.read(a.LATEST), DATE))
        self.assertEqual(repo.files[a.LATEST], repo.files[a.snapshot(DATE)])
        self.assertEqual(len(repo.read(a.month_path(DATE[:7]))[DATE]), 10)
        self.assertIn(a.diagnostic(DATE), repo.files)
        self.assertTrue(repo.connect().open(DATE))

    def test_initial_partial_has_no_latest_or_history(self):
        repo = Repository()
        self.fail_one(repo)
        for path in (a.LATEST, a.MARKDOWN, a.month_path(DATE[:7]), a.snapshot(DATE)):
            self.assertNotIn(path, repo.files)
        self.assertFalse(repo.connect().open(DATE))
        self.assertEqual(run(configured(repo))["archive_status"], "saved")

    def test_failed_upgrade_does_not_replace_previous_same_day_success(self):
        repo = Repository()
        legacy(repo)
        original = repo.files.copy()
        self.fail_one(repo)
        for path in (a.snapshot(DATE), a.LATEST, a.MARKDOWN, a.month_path(DATE[:7])):
            self.assertEqual(repo.files[path], original[path])
        self.assertFalse(repo.connect().open(DATE))
        self.assertTrue(run(configured(repo))["archive_complete"])

    def test_legacy_incomplete_latest_repaired_and_excluded(self):
        repo = Repository()
        repo.write(PREVIOUS)
        md = repo.files[a.MARKDOWN]
        legacy(repo, complete=False)
        db = repo.connect()
        self.assertFalse(db.open(DATE))
        self.assertEqual(set(db.load([PREVIOUS, DATE, "2026-12-23"])), {PREVIOUS})
        self.fail_one(repo)
        self.assertEqual(repo.files[a.LATEST], repo.files[a.snapshot(PREVIOUS)])
        self.assertEqual(repo.files[a.MARKDOWN], md)
        self.assertTrue(run(configured(repo))["archive_complete"])

    def test_bad_collection_and_good_research_have_distinct_flags(self):
        repo = Repository()
        original = p.probe
        def degraded(api, symbol, close, **kwargs):
            data = original(api, symbol, close, **kwargs)
            if symbol == "QQQ":
                data["status"] = "partial"
            return data
        with patch.object(p, "probe", side_effect=degraded):
            r = run(configured(repo))
        self.assertEqual((r["quality_status"], r["research_status"]), ("partial", "ok"))
        self.assertEqual(repo.read(a.diagnostic(DATE))["status"], "partial")
        self.assertNotIn(a.LATEST, repo.files)


class WindowTests(unittest.TestCase):
    def test_strict_and_eighty_percent_all_four_windows(self):
        for w, count in [(20, 16), (60, 48), (120, 96), (252, 202)]:
            with self.subTest(window=w):
                data = [{"iv": 99}] + [{}] * (w-count) + [{"iv": i+1} for i in range(count)]
                strict = history.location(data, "iv", w)
                flex = history.location(data, "iv", w, research=True)
                self.assertEqual((strict["status"], strict["rank"]), ("short_history", None))
                self.assertEqual((flex["minimum_n"], flex["n"], flex["reliability"]),
                                 (count, count, "partial"))
                self.assertAlmostEqual(flex["percentile"], 100 * (count-1)/count)
                self.assertEqual(flex["rank"], 100)
                self.assertEqual(flex["missing_pct"], round(100*(w-count)/w, 2))
                data[-2]["poor"] = ["iv"]
                invalid = history.location(data, "iv", w, research=True)
                self.assertEqual((invalid["status"], invalid["n"]), ("short_history", count-1))
                self.assertIsNone(invalid["rank"])

    def test_missing_current_cannot_inherit_last_valid_value(self):
        for row in ({}, {"iv": None}, {"iv": float("nan")}, {"iv": -1},
                    {"iv": .3, "poor": ["iv"]}):
            data = [{"iv": i+1} for i in range(19)] + [row]
            f = history.location(data, "iv", 20, research=True)
            self.assertEqual((f["n"], f["status"], f["percentile"]), (19, "missing_today", None))

    def test_recovered_samples_rejoin_strict_and_do_not_use_future(self):
        m = compute(pair(30))
        f = history.frame(m)
        f["weighted_volume"] = .39
        old = {d: dict(f, weighted_volume=.2+i*.01) for i, d in enumerate(SESSIONS[-20:-1])}
        old["2099-12-31"] = dict(f, weighted_volume=20)
        for d in SESSIONS[-5:-1]:
            old[d] = {}
        history.enrich(m, f, old, SESSIONS)
        self.assertIsNone(m["history"]["weighted_volume"]["20"]["rank"])
        new = m["research_history"]["weighted_volume"]["20"]
        self.assertEqual((new["n"], new["missing_pct"], new["rank"]), (16, 20, 100))
        for d in SESSIONS[-5:-1]:
            old[d] = dict(f, weighted_volume=.3)
        history.enrich(m, f, old, SESSIONS)
        for name in ("history", "research_history"):
            value = m[name]["weighted_volume"]["20"]
            self.assertEqual((value["rank"], value["reliability"]), (100, "full"))
            self.assertEqual(value["percentile"], 95)

    def test_no_invented_extremes_for_flat_history(self):
        t = history.location([{"iv": .25}]*16, "iv", 20, research=True)
        self.assertEqual((t["n"], t["status"], t["rank"]), (16, "flat_range", None))


class UniverseTests(unittest.TestCase):
    def test_listing_growth_does_not_invent_quotes_or_inflate_quality(self):
        second = contract("MU261231P00100000")
        base = {"snapshots": {SYM: snap()}}
        api = fake({"option_contracts": [contract(), second]}, base, {"snapshots": {}}, {"bars": {}})
        clock = Mock(side_effect=[CLOSE + timedelta(hours=1, seconds=i) for i in range(4)])
        data = p.probe(api, "MU", CLOSE, clock=clock)
        u = data["universe"]
        self.assertEqual((u["contracts_n"], u["snapshot_n"], u["same_day_evidence_n"]), (2, 1, 1))
        self.assertEqual((u["no_snapshot_n"], u["no_same_day_evidence_n"]), (1, 1))
        self.assertEqual((u["near_close_per_snapshot_pct"], data["coverage_pct"]["near_close"]), (100, 50))
        self.assertEqual(u["contracts_end_et"], "2026-12-22T17:00:01-05:00")
        self.assertEqual(data["status"], "partial")

    def test_empty_boundaries_and_feed_error(self):
        data = p.probe(fake({"option_contracts": [contract()]}, p.Problem("http_403"),
                            {"bars": {}}), "MU", CLOSE)
        self.assertIsNone(data["universe"]["snapshot_n"])
        self.assertIsNone(data["universe"]["same_day_evidence_n"])
        report = p.probe(fake({"option_contracts": [contract()]},
                              {"snapshots": {SYM: snap(bid=0)}}, {"bars": {}}), "MU", CLOSE)
        self.assertEqual(report["universe"]["two_sided_n"], 0)
        self.assertEqual(report["universe"]["snapshot_n"], 1)

    @patch("time.sleep", lambda _: None)
    def test_next_day_verify_is_archived_but_excluded_from_time_series(self):
        api = p.Client("fixture", "fake")
        api.open = Extended(1)
        now = CLOSE + timedelta(hours=11)
        repo = Repository()
        report = p.collect(api, None, now, lambda: now, study=configured(repo), verify_latest=True)
        self.assertEqual(report["us_date"], DATE)
        self.assertTrue(report["archive_complete"])
        self.assertEqual(repo.read(a.month_path(DATE[:7]))[DATE], {})
        private = repo.read(a.LATEST)["symbols"]["SPY"]
        self.assertFalse(private["history_eligible"])
        self.assertIsNotNone(private["weighted_iv"]["volume"]["value"])
        self.assertEqual(private["research_history"]["weighted_volume"]["20"]["n"], 0)
        public = p.public_quality(report)
        self.assertNotIn("roster_sha256", json.dumps(public))
        self.assertIn("roster_sha256", private["universe"])
        self.assertFalse(public["results"]["SPY"]["universe"]["query_same_et_day"])
        self.assertNotIn("261231C", json.dumps(private))
