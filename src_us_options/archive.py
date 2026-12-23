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
VERSION = "1.2"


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
        self.index = {"schema": VERSION, "reports": {}, "months": {}}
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
        oid = identifier(self.paths[path])
        blob = self.request("GET", "/git/blobs/" + oid)
        if blob["encoding"] != "base64" or blob["sha"] != oid:
            raise ArchiveError()
        raw = base64.b64decode("".join(blob["content"].split()), validate=True)
        # GitHub currently uses Git SHA-1 object IDs. SHA-256 also covers report contents.
        full = b"blob " + str(len(raw)).encode() + b"\x00" + raw
        if hashlib.sha1(full, usedforsecurity=False).hexdigest() != oid:
            raise ArchiveError()
        text = raw.decode()
        if expected and digest(text) != expected:
            raise ArchiveError()
        return text

    def open(self, day):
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
            return False
        self.index = json.loads(self.read(INDEX))
        reports = self.index["reports"]
        if (self.index["schema"] != VERSION or not reports or max(reports) > day
                or any(p.startswith(".github/workflows/") for p in self.paths)):
            raise ArchiveError()
        for d, record in reports.items():
            if (str(date.fromisoformat(d)) != d or self.paths.get(snapshot(d)) != record["oid"]
                    or d[:7] not in self.index["months"]):
                raise ArchiveError()
        latest = reports[max(reports)]
        if (self.paths.get(LATEST) != latest["oid"] or self.paths.get(MARKDOWN) != latest["md_oid"]
                or {p for p in self.paths if re.fullmatch(r"data/us_options/[0-9-]+\.json", p)}
                != {snapshot(d) for d in reports}):
            raise ArchiveError()
        for path, field in ((LATEST, "sha256"), (MARKDOWN, "md_sha256")):
            self.read(path, latest[field])
        return day in reports and reports[day]["complete"] is True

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
        return {d: self.month(d[:7])[d] for d in sessions[:-1] if d in self.index["reports"]}

    def publish(self, report, markdown, frames, complete):
        day = report["us_date"]
        if (self.repo_id != self.private() or report["schema"] != VERSION
                or str(date.fromisoformat(day)) != day
                or self.index["reports"].get(day, {}).get("complete")
                or any(d > day for d in self.index["reports"])):
            raise ArchiveError()
        text = encode(report)
        month = day[:7]
        series = encode({**self.month(month), day: frames})
        files = {snapshot(day): text, LATEST: text, MARKDOWN: markdown, month_path(month): series}
        def oid(content):
            raw = content.encode()
            return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\x00" + raw,
                                usedforsecurity=False).hexdigest()
        record = {"complete": complete, "sha256": digest(text), "md_sha256": digest(markdown),
                      "oid": oid(text), "md_oid": oid(markdown)}
        files[INDEX] = encode({"schema": VERSION, "reports": {**self.index["reports"], day: record},
                               "months": {**self.index["months"], month: digest(series)}})
        items = [{"path": p, "mode": "100644", "type": "blob", "content": v}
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
