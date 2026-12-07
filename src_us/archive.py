"""Versioned archives, conservative replacement, atomic publication."""

from copy import deepcopy
from hashlib import sha256
import json
import os
import tempfile
from pathlib import Path

from .analytics import score_composites, score_exclusions
from .settings import settings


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
        reasons = score_exclusions(fresh["industry_chains"])
        for key in ("benchmarks", "sectors", "themes", "industry_chains"):
            id_field = "id" if key == "industry_chains" else "symbol"
            current = {r[id_field]: r for r in fresh[key]}
            for r in old[key]:
                new = current.get(r[id_field], {})
                protected = r
                if key == "industry_chains" and new:
                    reason = reasons[new["id"]]
                    if r["valid"] > new["valid"] or (
                        r["quality_status"] == "complete" and reason == "incomplete_sample"
                    ):
                        regression(r[id_field])
                    # A supplied reason is checked against the actual sample and peers.
                    if "score_eligible" in new:
                        eligible = reason not in ("small_sample", "incomplete_sample")
                        if (
                            "score" not in new
                            or "score_exclusion_reason" not in new
                            or new["score_eligible"] is not eligible
                            or new.get("score_exclusion_reason") != reason
                            or (new.get("score") is None) != (reason is not None)
                        ):
                            regression(r[id_field])
                        protected = r.copy()
                        if reason is None:
                            protected.pop("score_exclusion_reason", None)
                        if (
                            reason in ("small_sample", "insufficient_peer_group")
                            and r["expected"] == new["expected"]
                        ):
                            protected.pop("score", None)
                if missing_values(protected, new):
                    regression(r[id_field])
        if missing_values(old["risk"], fresh["risk"]) or missing_values(old["macro"], fresh["macro"]):
            regression("宏观")
        if all(old.get(k) == v for k, v in fresh.items() if k != "universe_sources"):
            fresh["universe_sources"] = old["universe_sources"]
    if old.get("mail_reserved"):
        fresh["mail_reserved"] = True
    return fresh


def old_scoring(day):
    return day["schema_version"] == 2 and any("score_eligible" not in r for r in day["industry_chains"])


def recalculated_path(source):
    return source.parent.parent / "us_recalculated" / source.name


def source_hash(path):
    # Git blobs use LF; a Windows checkout may materialize the same file as CRLF.
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def recalculate(source, cfg):
    original = load(source)
    if original["schema_version"] != 2:
        raise ValueError(f"{source.name} 缺少 V2 产业链统计")
    fresh = deepcopy(original)
    score_composites(fresh["industry_chains"], cfg["weights"])
    fresh["score_weights"] = dict(cfg["weights"])
    fresh["source_archive_sha256_lf"] = source_hash(source)
    dest = recalculated_path(source)
    preserve(original, fresh)
    if dest.exists():
        previous = load(dest)
        if previous.get("source_archive_sha256_lf") != fresh["source_archive_sha256_lf"]:
            raise ValueError(f"{source.name} 原始归档校验值已变化")
        preserve(previous, fresh)
    write(dest, serialize(fresh))
    return fresh


def report_day(source):
    original = load(source)
    if not old_scoring(original):
        return original
    dest = recalculated_path(source)
    if not dest.exists():
        recalculate(source, settings())
    revised = load(dest)
    if (
        revised.get("source_archive_sha256_lf") != source_hash(source)
        or old_scoring(revised)
        or not revised.get("score_weights")
    ):
        raise ValueError(f"{dest.name} 重算结果与原始归档或评分规则不匹配")
    preserve(original, revised)
    # Verify all scores against the immutable observations, including qualified
    # baskets whose legacy scores are numeric but use the wrong peer group.
    expected = deepcopy(original["industry_chains"])
    score_composites(expected, revised["score_weights"])
    if {r["id"]: r["score"] for r in expected} != {
        r["id"]: r["score"] for r in revised["industry_chains"]
    }:
        raise ValueError(f"{dest.name} 重算评分与原始因子不一致")
    return revised
