"""Private-only Git database adapter. One fast-forward publishes the complete session."""
import base64
import hashlib
import json
import re
import time
from datetime import date
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPOSITORY = "yu846276291-ux/big-rabbit-options-private"
API = "https://api.github.com/repos/" + REPOSITORY
INDEX = "data/us_options/index.json"
LATEST = "us_options_latest.json"
MARKDOWN = "us_options_latest.md"
VERSION = "1.2.1"
LEGACY_VERSION = "1.2"


class ArchiveError(Exception):
    """Do not expose remote text, paths, credentials or private payloads to Actions."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(content):
    return hashlib.sha256(content.encode()).hexdigest()


def snapshot(day):
    return f"data/us_options/{day}.json"


def diagnostic(day, suffix="json"):
    return f"data/us_options/partial/{day}.{suffix}"


def object_id(content):
    raw = content.encode()
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\x00" + raw,
                        usedforsecurity=False).hexdigest()


def is_complete(report, day):
    return (report.get("schema") == VERSION and report.get("us_date") == day
            and report.get("archive_complete") is True
            and report.get("status") == report.get("quality_status") == report.get("research_status") == "ok"
            and report.get("archive_status") == "saved" and report.get("complete") is True)


def month_path(month):
    return f"data/us_options/series/{month}.json"


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ArchiveError()
    return value


class Archive:
    def __init__(self, token):
        self.token = token
        self.http = build_opener(NoRedirect()).open
        self.index = {"schema": VERSION, "reports": {}, "months": {}, "partial": {}}
        self.months = {}
        self.paths = {}

    def request(self, method, route, **payload):
        body = encode(payload).encode() if payload else None
        req = Request(API + route, method=method, data=body, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/vnd.github+json", "Content-Type": "application/json",
        })
        for attempt in range(3):
            try:
                with self.http(req, timeout=20) as response:
                    if response.geturl() != req.full_url:
                        raise ArchiveError()
                    return json.load(response)
            except HTTPError as exc:
                exc.close()
                if exc.code != 429 and exc.code < 500:
                    raise ArchiveError() from None
            except (OSError, HTTPException, ValueError):
                pass
            if attempt < 2:
                time.sleep(2 ** attempt)
        raise ArchiveError()

    def private(self):
        info = self.request("GET", "")
        if (info["private"] is not True or info["visibility"] != "private" or info["fork"]
                or info["full_name"] != REPOSITORY or info["default_branch"] != "main"
                or info["archived"] or info.get("has_pages")):
            raise ArchiveError()
        return info["id"]

    def read(self, path, expected=None):
        return self.read_object(self.paths[path], expected)

    def read_object(self, oid, expected=None):
        oid = identifier(oid)
        blob = self.request("GET", "/git/blobs/" + oid)
        if blob["encoding"] != "base64" or blob["sha"] != oid:
            raise ArchiveError()
        raw = base64.b64decode("".join(blob["content"].split()), validate=True)
        text = raw.decode()
        if object_id(text) != oid or (expected is not None and digest(text) != expected):
            raise ArchiveError()
        return text

    def open(self, day):
        self.months.clear()
        self.restore = {}
        self.repo_id = self.private()
        ref = self.request("GET", "/git/ref/heads/main")
        self.parent = identifier(ref["object"]["sha"])
        self.base = identifier(self.request("GET", "/git/commits/" + self.parent)["tree"]["sha"])
        tree = self.request("GET", "/git/trees/" + self.base + "?recursive=1")
        if tree["truncated"] or tree["sha"] != self.base:
            raise ArchiveError()
        self.paths = {x["path"]: x["sha"] for x in tree["tree"] if x["type"] == "blob"}
        if INDEX not in self.paths:
            if any(p.startswith(("data/us_options/", "us_options_latest.", ".github/workflows/"))
                   for p in self.paths):
                raise ArchiveError()
            self.index = {"schema": VERSION, "reports": {}, "months": {}, "partial": {}}
            return False
        self.index = json.loads(self.read(INDEX))
        reports = self.index["reports"]
        legacy = self.index["schema"] == LEGACY_VERSION
        if (not legacy and self.index["schema"] != VERSION
                or (reports and max(reports) > day)
                or any(p.startswith(".github/workflows/") for p in self.paths)):
            raise ArchiveError()
        partial = self.index.setdefault("partial", {})
        if not reports and not partial:
            raise ArchiveError()
        for d, record in partial.items():
            if (str(date.fromisoformat(d)) != d or self.paths.get(diagnostic(d)) != record["oid"]
                    or self.paths.get(diagnostic(d, "md")) != record["md_oid"]):
                raise ArchiveError()
        for d, record in reports.items():
            if legacy:
                record["version"] = LEGACY_VERSION
            if (str(date.fromisoformat(d)) != d or self.paths.get(snapshot(d)) != record["oid"]
                    or d[:7] not in self.index["months"]
                    or record["version"] not in (LEGACY_VERSION, VERSION)
                    or type(record["complete"]) is not bool):
                raise ArchiveError()
        if ({p for p in self.paths if re.fullmatch(r"data/us_options/[0-9-]+\.json", p)}
                != {snapshot(d) for d in reports}):
            raise ArchiveError()
        latest_day = max((d for d, item in reports.items() if item["complete"]), default=None)
        # 1.2 promoted partial runs to latest. Validate that tree before repairing aliases.
        alias_day = max(reports) if legacy else latest_day
        if alias_day is None:
            if LATEST in self.paths or MARKDOWN in self.paths:
                raise ArchiveError()
            return False
        latest = reports[alias_day]
        if self.paths.get(LATEST) != latest["oid"] or self.paths.get(MARKDOWN) != latest["md_oid"]:
            raise ArchiveError()
        doc = json.loads(self.read(LATEST, latest["sha256"]))
        self.read(MARKDOWN, latest["md_sha256"])
        if doc.get("us_date") != alias_day or doc.get("schema") != latest["version"]:
            raise ArchiveError()
        if alias_day != latest_day:
            if latest_day:
                prior = reports[latest_day]
                self.restore = {LATEST: self.read(snapshot(latest_day), prior["sha256"]),
                                MARKDOWN: self.read_object(prior["md_oid"], prior["md_sha256"])}
                saved = json.loads(self.restore[LATEST])
                if saved["us_date"] != latest_day or saved["schema"] != LEGACY_VERSION:
                    raise ArchiveError()
            else:
                self.restore = {LATEST: None, MARKDOWN: None}
        if alias_day != day or latest["version"] != VERSION or not latest["complete"]:
            return False
        if not is_complete(doc, day):
            raise ArchiveError()
        self.month(day[:7])  # A missing or corrupt series must never authorize a skip.
        return True

    def month(self, key):
        if key not in self.months:
            checksum = self.index["months"].get(key)
            if not checksum and month_path(key) in self.paths:
                raise ArchiveError()
            data = json.loads(self.read(month_path(key), checksum)) if checksum else {}
            expected = {d for d in self.index["reports"] if d[:7] == key}
            if set(data) != expected:
                raise ArchiveError()
            self.months[key] = data
        return self.months[key]

    def load(self, sessions):
        return {d: self.month(d[:7])[d] for d in sessions[:-1]
                if self.index["reports"].get(d, {}).get("complete") is True}

    def publish(self, report, markdown, frames, complete):
        day = report["us_date"]
        previous = self.index["reports"].get(day, {})
        if (self.repo_id != self.private() or report["schema"] != VERSION
                or str(date.fromisoformat(day)) != day
                or (previous.get("complete") and previous.get("version") == VERSION)
                or complete != is_complete(report, day)
                or (not complete and (report.get("complete") is not False or report.get("status") != "partial"
                                       or report.get("archive_status") != "saved_partial"))
                or any(d > day for d in self.index["reports"])):
            raise ArchiveError()
        text = encode(report)
        record = {"complete": complete, "version": VERSION, "sha256": digest(text),
                  "md_sha256": digest(markdown), "oid": object_id(text), "md_oid": object_id(markdown)}
        index = {**self.index, "schema": VERSION}
        if complete:
            month = day[:7]
            series = encode({**self.month(month), day: frames})
            files = {snapshot(day): text, LATEST: text, MARKDOWN: markdown, month_path(month): series}
            index["reports"] = {**self.index["reports"], day: record}
            index["months"] = {**self.index["months"], month: digest(series)}
        else:
            # Diagnostics never enter the complete series or displace a good same-day report.
            files = {**self.restore, diagnostic(day): text, diagnostic(day, "md"): markdown}
            index["partial"] = {**self.index["partial"], day: record}
        files[INDEX] = encode(index)
        items = [{"path": p, "mode": "100644", "type": "blob",
                  **({"content": v} if v is not None else {"sha": None})}
                 for p, v in files.items()]
        tree = self.request("POST", "/git/trees", base_tree=self.base, tree=items)
        tree_sha = identifier(tree["sha"])
        commit = self.request("POST", "/git/commits", parents=[self.parent], tree=tree_sha,
                              message="Options research " + day)
        head = identifier(commit["sha"])
        # A racing update rejects this fast-forward. On timeout the next run checks the index.
        result = self.request("PATCH", "/git/refs/heads/main", sha=head, force=False)
        if result["object"]["sha"] != head:
            raise ArchiveError()
