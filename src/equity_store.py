"""One immutable observation per exchange/code and trading date; prices CNY, volume shares."""

import gzip
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

VERSION = 1


def pack(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        f.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def save_json(path, value):
    atomic(path, pack(value) + b"\n")


def day_path(root, day, sha=None):
    folder = root / "data/equity_daily"
    original = folder / f"{day}.jsonl.gz"
    pointer = folder / "revisions" / f"{day}.json"
    if sha is None and pointer.exists():
        sha = json.loads(pointer.read_bytes())["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("无效的行情版本指针")
        revised = pointer.with_name(f"{day}.{sha}.jsonl.gz")
        if not revised.is_file() or digest(revised.read_bytes()) != sha:
            raise ValueError(f"{day} 修订版本校验失败")
        return revised
    if sha is not None:
        if not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("无效的行情 SHA256")
        revised = pointer.with_name(f"{day}.{sha}.jsonl.gz")
        candidate = revised if revised.is_file() else original
        if not candidate.is_file() or digest(candidate.read_bytes()) != sha:
            raise ValueError(f"{day} 指定行情版本不存在或校验失败")
        return candidate
    return original


def quality_path(root, day):
    return root / "data/equity_quality" / f"{day}.json"


def read_day(root, day, sha=None):
    path = day_path(root, day, sha)
    blob = path.read_bytes()
    first, body = gzip.decompress(blob).split(b"\n", 1)
    meta = json.loads(first)
    if (
        meta["equity_schema_version"] != VERSION
        or meta["date"] != str(day)
        or digest(body) != meta["rows_sha256"]
    ):
        raise ValueError(f"{day} 个股归档校验失败")
    rows = [json.loads(line) for line in body.splitlines()]
    keys = [r["code"] for r in rows]
    if keys != sorted(set(keys)) or len(rows) != meta["count"] or any(r["date"] != str(day) for r in rows):
        raise ValueError(f"{day} 归档代码或日期异常")
    return meta, rows, digest(blob)


def write_day(root, meta, rows):
    day = meta["date"]
    rows = sorted(rows, key=lambda r: r["code"])
    if not rows or len({r["code"] for r in rows}) != len(rows) or any(r["date"] != day for r in rows):
        raise ValueError("日期不符、空表或重复代码")
    path = day_path(root, day)
    if path.exists():
        prior, old, prior_sha = read_day(root, day)
        current = {r["code"]: r for r in rows}
        for r in old:
            new = current.get(r["code"])
            if new is not None and new.get("turnover_rate") is None:
                if r.get("turnover_rate") is not None:
                    new["turnover_rate"] = r["turnover_rate"]
            if new is None or any(new.get(k) != v for k, v in r.items() if v is not None):
                raise ValueError(f"{day} {r['code']} 已归档行情缺失或冲突")
        for code, point in prior["indices"].items():
            if point is not None and meta["indices"].get(code) != point:
                raise ValueError(f"{day} 指数 {code} 观测冲突")
    body = b"".join(pack(r) + b"\n" for r in rows)
    header = dict(meta, equity_schema_version=VERSION, count=len(rows), rows_sha256=digest(body))
    if path.exists() and prior == header:
        return prior, rows, prior_sha
    blob = gzip.compress(pack(header) + b"\n" + body, compresslevel=6, mtime=0)
    sha = digest(blob)
    if not path.exists():
        atomic(path, blob)
    elif path.read_bytes() != blob:
        folder = root / "data/equity_daily/revisions"
        atomic(folder / f"{day}.{sha}.jsonl.gz", blob)
        save_json(folder / f"{day}.json", {"sha256": sha})
    return header, rows, sha
