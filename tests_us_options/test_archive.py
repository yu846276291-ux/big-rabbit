"""In-memory Git API double. No GitHub access or real data in tests."""
import base64
import hashlib
import io
import json
import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from src_us_options import archive as a


class Repository:
    def __init__(self):
        self.info = {"id": 12, "private": True, "visibility": "private", "fork": False,
                     "full_name": a.REPOSITORY, "default_branch": "main", "archived": False}
        self.head = "a"*40
        self.root = "b"*40
        self.files = {}
        self.blobs = {}
        self.reject = False
        self.writes = 0

    def api(self, method, path, **data):
        if method == "GET":
            if not path:
                return self.info
            if path == "/git/ref/heads/main":
                return {"object": {"sha": self.head}}
            if path == "/git/commits/" + self.head:
                return {"tree": {"sha": self.root}}
            if path == "/git/trees/" + self.root + "?recursive=1":
                return {"truncated": False, "sha": self.root,
                        "tree": [{"path": p, "type": "blob", "sha": v} for p, v in self.files.items()]}
            if path.startswith("/git/blobs/"):
                oid = path.split("/")[-1]
                return {"encoding": "base64", "sha": oid,
                        "content": base64.b64encode(self.blobs[oid]).decode()}
        self.writes += 1
        if path == "/git/trees":
            assert data["base_tree"] == self.root
            self.pending = self.files.copy()
            for x in data["tree"]:
                if "sha" in x and x["sha"] is None:
                    self.pending.pop(x["path"])
                    continue
                raw = x["content"].encode()
                key = hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()
                self.blobs[key] = raw
                self.pending[x["path"]] = key
            return {"sha": "c"*40}
        if path == "/git/commits":
            assert data["parents"] == [self.head]
            return {"sha": "d"*40}
        if path == "/git/refs/heads/main":
            assert method == "PATCH" and data["force"] is False
            if self.reject:
                raise a.ArchiveError()
            self.files = self.pending
            return {"object": {"sha": data["sha"]}}
        raise AssertionError("unexpected Git endpoint")

    def connect(self):
        handle = a.Archive("fixture")
        handle.request = self.api
        return handle

    def write(self, d, complete=True):
        db = self.connect()
        if db.open(d):
            return False
        report = {"schema": a.VERSION, "us_date": d, "status": "ok" if complete else "partial",
                  "complete": complete, "quality_status": "ok", "research_status": "ok" if complete else "partial",
                  "archive_status": "saved" if complete else "saved_partial", "archive_complete": complete}
        db.publish(report, "测试 " + d, {"MU": {"iv30": .31}}, complete)
        return True

    def read(self, path):
        return json.loads(self.blobs[self.files[path]])

    def put(self, path, obj):
        text = a.encode(obj)
        self.files[path] = a.object_id(text)
        self.blobs[self.files[path]] = text.encode()


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repository()
        self.day = "2026-12-22"

    def test_private_owner_only_and_check_again_before_publish(self):
        for key, value in (("visibility", "public"), ("private", False), ("default_branch", "old"),
                           ("archived", True), ("has_pages", True), ("fork", True), ("full_name", "x/y")):
            with patch.dict(self.repo.info, {key: value}), self.assertRaises(a.ArchiveError):
                self.repo.write(self.day)
        db = self.repo.connect()
        db.open(self.day)
        self.repo.info["private"] = False
        with self.assertRaises(a.ArchiveError):
            db.publish({"schema": a.VERSION, "us_date": self.day}, "", {}, True)
        self.assertEqual(self.repo.writes, 0)

    def test_atomic_report_paths_and_dedup_across_months(self):
        self.repo.write(self.day)
        self.assertFalse(self.repo.write(self.day))
        self.assertEqual(self.repo.writes, 3)
        self.assertEqual(self.repo.files[a.LATEST], self.repo.files[a.snapshot(self.day)])
        self.assertIn(a.MARKDOWN, self.repo.files)
        next_day = "2027-01-04"
        self.repo.write(next_day)
        db = self.repo.connect()
        self.assertTrue(db.open(next_day))
        self.assertEqual(db.load([self.day, next_day]), {self.day: {"MU": {"iv30": .31}}})
        with self.assertRaises(a.ArchiveError):
            self.repo.write(self.day)

    def test_partial_rerun_race_and_recovery(self):
        self.repo.write(self.day, False)
        original = self.repo.files.copy()
        self.repo.reject = True
        with self.assertRaises(a.ArchiveError):
            self.repo.write(self.day)
        self.assertEqual(self.repo.files, original)
        self.repo.reject = False
        self.assertTrue(self.repo.write(self.day))
        self.assertFalse(self.repo.write(self.day))

    def test_tampering_and_missing_manifest(self):
        for p in (a.LATEST, a.INDEX, a.MARKDOWN, a.month_path(self.day[:7])):
            repo = Repository()
            repo.write(self.day)
            repo.blobs[repo.files[p]] = b"invalid"
            with self.assertRaises(a.ArchiveError):
                repo.write("2026-12-23")
        self.repo.write(self.day)
        del self.repo.files[a.INDEX]
        with self.assertRaises(a.ArchiveError):
            self.repo.write(self.day)

    def test_two_year_index_month_rotation(self):
        first = date(2025, 1, 1)
        days = [str(first + timedelta(days=i)) for i in range(731)
                if (first + timedelta(days=i)).weekday() < 5]
        for d in days:
            self.repo.write(d)
        db = self.repo.connect()
        self.assertTrue(db.open(days[-1]))
        self.assertEqual(len(db.load(days[-260:])), 259)
        self.assertLessEqual(len(db.months), 14)
        self.assertEqual(len(db.index["reports"]), len(days))
        self.assertIn(a.snapshot(days[0]), self.repo.files)

    @patch("time.sleep")
    def test_token_bound_to_fixed_api_and_transient_retry(self, sleep):
        db = a.Archive("fixture")
        response = io.BytesIO(b"{}")
        response.geturl = lambda: a.API
        db.http = Mock(side_effect=[OSError(), HTTPError("x", 503, "secret", {}, None), response])
        self.assertEqual(db.request("GET", ""), {})
        self.assertEqual(db.http.call_args.args[0].full_url, a.API)
        self.assertEqual(sleep.call_count, 2)
        self.assertIsNone(a.NoRedirect().redirect_request())
        db.http = Mock(side_effect=HTTPError("x", 403, "secret", {}, None))
        with self.assertRaises(a.ArchiveError):
            db.request("GET", "")
        self.assertEqual(db.http.call_count, 1)
