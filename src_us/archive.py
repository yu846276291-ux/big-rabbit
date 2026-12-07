"""Versioned archives, conservative replacement, atomic publication."""

import json
import os
import tempfile
from pathlib import Path


def write(path, text):
    data = text.encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    d = json.loads(path.read_bytes())
    if d["date"] != path.stem or d["schema_version"] not in (1, 2):
        raise ValueError(f"美股归档格式异常 {path.name}")
    return d


def serialize(d):
    def pack(x):
        return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    fields = []
    for key, v in d.items():
        if key == "stocks":
            body = "{\n" + ",\n".join(pack(s) + ":" + pack(r) for s, r in v.items()) + "\n}"
        elif isinstance(v, list) and v and isinstance(v[0], dict):
            body = "[\n" + ",\n".join(map(pack, v)) + "\n]"
        else:
            body = pack(v)
        fields.append(pack(key) + ":" + body)
    return "{\n" + ",\n".join(fields) + "\n}\n"


def missing_values(old, new):
    for key, before in old.items():
        after = new.get(key)
        if before is None:
            continue
        if after is None:
            return True
        if isinstance(before, dict):
            if not isinstance(after, dict) or missing_values(before, after):
                return True
            if key == "samples" and any(after[k] < count for k, count in before.items()):
                return True
    return False


def preserve(old, fresh):
    if old["date"] != fresh["date"]:
        raise ValueError("归档日期不匹配")
    if old["schema_version"] == 1:
        # V1 did not store its full roster or individual quotes. Retain its published
        # fields verbatim alongside the independently recomputed V2 observations.
        fresh["legacy_v1"] = old
        for symbol, obs in old["macro"].items():
            if obs and fresh["macro"].get(symbol) is None:
                fresh["macro"][symbol] = obs
        fresh["quality_checks"]["macro_missing"] = [s for s, v in fresh["macro"].items() if v is None]
    else:
        if "legacy_v1" in old:
            fresh["legacy_v1"] = old["legacy_v1"]

        def regression(label):
            raise ValueError(f"{old['date']} {label} 有效数据减少，保留原归档")

        for s, r in old["stocks"].items():
            if missing_values(r, fresh["stocks"].get(s, {})):
                regression(s)
        for key in ("benchmarks", "sectors", "themes", "industry_chains"):
            id_field = "id" if key == "industry_chains" else "symbol"
            current = {r[id_field]: r for r in fresh[key]}
            for r in old[key]:
                new = current.get(r[id_field], {})
                if missing_values(r, new) or (key == "industry_chains" and r["valid"] > new["valid"]):
                    regression(r[id_field])
        if missing_values(old["risk"], fresh["risk"]) or missing_values(old["macro"], fresh["macro"]):
            regression("宏观")
        if all(old.get(k) == v for k, v in fresh.items() if k != "universe_sources"):
            fresh["universe_sources"] = old["universe_sources"]
    if old.get("mail_reserved"):
        fresh["mail_reserved"] = True
    return fresh
