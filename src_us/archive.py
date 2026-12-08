"""Versioned archives, conservative replacement, atomic publication."""

from copy import deepcopy
from datetime import date, timedelta
from hashlib import sha256
import json
import os
import tempfile
from pathlib import Path

from .analytics import apply_rank_window, score_composites, score_exclusions
from .collector import calendars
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
                        if (
                            reason == "small_sample"
                            and r["expected"] == new["expected"]
                            and new["lead_frequency"] is None
                        ):
                            # A complete one/two-stock basket is deliberately absent from daily rankings.
                            protected.pop("lead_frequency", None)
                            protected["score_inputs"] = {
                                k: v for k, v in r["score_inputs"].items() if k != "lead_frequency"
                            }
                            protected["ranks"] = {k: v for k, v in r["ranks"].items() if k != "1"}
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


def frequency_sessions(day):
    sessions = calendars.get_calendar("NYSE").valid_days(day - timedelta(days=20), day)[-5:]
    if len(sessions) != 5 or sessions[-1].date() != day:
        raise ValueError(f"{day} 不是有效的五交易日窗口终点")
    return sessions.date


def replay_scores(source, original, weights):
    if original["schema_version"] != 2:
        raise ValueError(f"{source.name} 缺少 V2 产业链统计")
    day = date.fromisoformat(original["date"])
    window, baskets = [], []
    for session in frequency_sessions(day):
        path = source.with_name(f"{session}.json")
        if not path.is_file():
            raise ValueError(f"{day} 评分窗口缺少原始归档 {path.name}")
        snapshot = original if session == day else load(path)
        if snapshot["schema_version"] != 2 or not snapshot.get("industry_chains"):
            raise ValueError(f"{path.name} 缺少产业链行情")
        baskets.append(snapshot["industry_chains"])
        window.append({"date": str(session), "source_sha256_lf": source_hash(path)})
    fresh = deepcopy(original)
    for entry, (ranks, top, bottom) in zip(window, apply_rank_window(fresh["industry_chains"], baskets)):
        entry.update(eligible_count=len(ranks), top=top, bottom=bottom)
    score_composites(fresh["industry_chains"], weights)
    fresh["score_weights"] = dict(weights)
    fresh["lead_frequency_window"] = window
    fresh["source_archive_sha256_lf"] = window[-1]["source_sha256_lf"]
    return fresh


def recalculate(source, cfg):
    original = load(source)
    fresh = replay_scores(source, original, cfg["weights"])
    dest = recalculated_path(source)
    preserve(original, fresh)
    if dest.exists():
        previous = load(dest)
        if previous.get("source_archive_sha256_lf") != fresh["source_archive_sha256_lf"]:
            raise ValueError(f"{source.name} 原始归档校验值已变化")
        if "lead_frequency_window" in previous:
            old_hashes = {d["date"]: d["source_sha256_lf"] for d in previous["lead_frequency_window"]}
            new_hashes = {d["date"]: d["source_sha256_lf"] for d in fresh["lead_frequency_window"]}
            if old_hashes != new_hashes:
                raise ValueError(f"{source.name} 五日排名窗口的原始归档校验值已变化")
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
    expected = replay_scores(source, original, revised["score_weights"])
    if (
        expected["lead_frequency_window"] != revised.get("lead_frequency_window")
        or expected["industry_chains"] != revised["industry_chains"]
    ):
        raise ValueError(f"{dest.name} 重算排名或评分与五日原始归档不一致")
    return revised
