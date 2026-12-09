"""Deterministic stratified independent checks; historical Sina bars do not supply traded value."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from statistics import median

from equity_sources import INDEX, clock, get
from equity_store import save_json


def limit_side(r):
    if r["status"] != "traded" or r["close"] is None:
        return None
    for side in ("upper_limit", "lower_limit"):
        if r[side] and abs(r["close"] - r[side]) < 0.005:
            return side
    return None


def sample(rows, day, core):
    active = [r for r in rows if r["status"] == "traded" and r["pct_chg"] is not None]

    def key(r, salt="panel"):
        return hashlib.sha256((salt + r["code"]).encode()).digest()

    active.sort(key=key)
    groups = defaultdict(list)
    for r in active:
        groups[r["exchange"]].append(r)
    picked = {}

    def take(xs, n):
        for r in xs[:n]:
            picked[r["code"]] = r

    take(sorted((r for r in active if r["code"] in core), key=lambda r: key(r, day)), 12)
    for side in ("upper_limit", "lower_limit"):
        take(sorted((r for r in active if limit_side(r) == side), key=lambda r: key(r, day)), 2)
    extremes = sorted(active, key=lambda r: r["pct_chg"])
    take(extremes, 2)
    take(extremes[::-1], 2)
    # Stable panel limits repeated historical downloads. Rotate within each daily stratum.
    buckets = defaultdict(deque)
    for market, group in sorted(groups.items()):
        cutoff = median(r["amount"] for r in group)
        for r in sorted(group[:120], key=lambda r: key(r, day)):
            buckets[market, r["pct_chg"] > 0, r["amount"] >= cutoff].append(r)
    while len(picked) < 64 and any(buckets.values()):
        for bucket in buckets.values():
            if bucket and len(picked) < 64:
                r = bucket.popleft()
                picked[r["code"]] = r
    return list(picked.values())


def compare(r, obs):
    tolerance = {
        "close": 0.011,
        "pct_chg": 0.031,
        "amount": max(10000, (r["amount"] or 0) * 0.002),
        "volume": max(100, (r["volume"] or 0) * 0.001),
    }
    diffs = {
        k: round(obs[k] - r[k], 6) for k in tolerance if obs.get(k) is not None and r.get(k) is not None
    }
    failed = [k for k, v in diffs.items() if abs(v) > tolerance[k]]
    return dict(
        code=r["code"],
        reference={k: obs.get(k) for k in tolerance},
        delta=diffs,
        failed=failed,
        unavailable=sorted(tolerance.keys() - diffs.keys()),
        status="mismatch"
        if failed
        else ("verified" if len(diffs) == 4 else "partial" if diffs else "unverified"),
    )


def tencent(rows, day):
    syms = ",".join(r["exchange"] + r["code"] for r in rows)
    result = {}
    for line in get("https://qt.gtimg.cn/q=" + syms).content.decode("gbk").splitlines():
        f = line.split("~")
        if len(f) > 48 and f[30][:8] == day.replace("-", "") and f[30][8:12] >= "1500":
            result[f[2]] = dict(
                close=float(f[3]),
                pct_chg=float(f[32]),
                amount=float(f[35].split("/")[-1]),
                volume=float(f[36]) * (1 if f[2].startswith(("688", "689")) else 100),
                turnover_rate=float(f[38]) if f[38] else None,
            )
    return result


def fill_turnover(rows, day):
    errors = []
    missing = [r for r in rows if r["status"] == "traded" and r["turnover_rate"] is None]

    def batch(group):
        try:
            points = tencent(group, day)
            for r in group:
                p = points.get(r["code"])
                if p and abs(r["close"] - p["close"]) <= 0.011 and p["turnover_rate"] is not None:
                    r["turnover_rate"] = p["turnover_rate"]
            return None
        except Exception as exc:
            return type(exc).__name__

    with ThreadPoolExecutor(max_workers=2) as pool:
        failures = pool.map(batch, [missing[i : i + 80] for i in range(0, len(missing), 80)])
        errors.extend("腾讯换手率批次 " + e for e in failures if e)
    return errors


def sina(root, r, day, asof, previous):
    sym = r["exchange"] + r["code"]
    path = root / "output/equity_verify" / asof / (sym + ".json")
    if path.exists():
        bars = json.loads(path.read_bytes())
    else:
        raw = get(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            {"symbol": sym, "scale": 240, "ma": "no", "datalen": 1023},
        ).json()
        if not isinstance(raw, list):
            raise ValueError("新浪无日线")
        bars = {v["day"]: [float(v["close"]), int(v["volume"])] for v in raw}
        save_json(path, bars)
    if day not in bars:
        return {}
    close, volume = bars[day]
    obs = dict(close=close, volume=volume)
    prior = bars.get(previous)
    # Only unadjusted close is available. Skip ex-rights and gaps rather than compare incompatible bases.
    if prior and prior[0] > 0 and r["pre_close"] and abs(prior[0] - r["pre_close"]) < 0.005:
        obs["pct_chg"] = 100 * (close / prior[0] - 1)
    return obs


def verify(root, rows, day, today, core, previous=None):
    targets = sample(rows, day, core)
    errors = []
    fetch_time = clock()
    if day == today:
        source = "腾讯带日期收盘快照"
        try:
            obs = tencent(targets, day)
        except Exception as exc:
            errors.append(type(exc).__name__)
            obs = {}
        checks = [compare(r, obs.get(r["code"], {})) for r in targets]
    else:
        source = "新浪不复权日线"

        def check(r):
            try:
                return compare(r, sina(root, r, day, today, previous))
            except Exception as exc:
                return dict(compare(r, {}), error=type(exc).__name__)

        with ThreadPoolExecutor(max_workers=3) as pool:
            checks = list(pool.map(check, targets))
    for check in checks:
        if check.get("error"):
            errors.append(check["code"] + " " + check["error"])
    observed = sum(bool(c["delta"]) for c in checks)
    passed = sum(c["status"] in ("partial", "verified") for c in checks)
    return dict(
        check_version=2,
        source=source,
        collected_at=fetch_time,
        target=len(checks),
        observed=observed,
        passed=passed,
        full=sum(c["status"] == "verified" for c in checks),
        pass_rate=passed / observed if observed else None,
        checks=checks,
        errors=errors,
    )


def reference_origin(verification):
    """Identify the sources and times of the observations actually used."""
    entries = [c for c in verification["checks"] if c["delta"]]
    if not entries:
        return verification
    sources = {c.get("source", verification["source"]) for c in entries}
    times = {c.get("collected_at", verification["collected_at"]) for c in entries}
    if len(sources) == len(times) == 1:
        return dict(verification, source=sources.pop(), collected_at=times.pop())
    checks = [
        dict(c, source=c.get("source", verification["source"]),
             collected_at=c.get("collected_at", verification["collected_at"]))
        for c in verification["checks"]
    ]
    return dict(verification, source="、".join(sorted(sources)), collected_at=max(times), checks=checks)


def retain_checks(old, fresh):
    saved = {c["code"]: c for c in old["checks"]}
    for i, c in enumerate(fresh["checks"]):
        prev = saved.get(c["code"])
        if prev and not c["failed"] and set(c["delta"]) < set(prev["delta"]):
            fresh["checks"][i] = dict(
                prev,
                source=prev.get("source", old["source"]),
                collected_at=prev.get("collected_at", old["collected_at"]),
            )
    checks = fresh["checks"]
    fresh["observed"] = sum(bool(c["delta"]) for c in checks)
    fresh["passed"] = sum(c["status"] in ("verified", "partial") for c in checks)
    fresh["full"] = sum(c["status"] == "verified" for c in checks)
    fresh["pass_rate"] = fresh["passed"] / fresh["observed"] if fresh["observed"] else None
    if all(fresh[k] == old.get(k) for k in ("source", "checks", "errors")):
        return old
    return reference_origin(fresh)


def quality(meta, rows, sha, verification, legacy, failures):
    active = sum(r["status"] == "traded" for r in rows)
    no_trade = [r["code"] for r in rows if r["status"] == "no_trade"]
    missing = [r["code"] for r in rows if r["status"] == "invalid"]
    expected = len(rows) - len(no_trade)
    concept = (legacy or {}).get("concept_rows", [])
    known = (legacy or {}).get("concept_universe_count")
    sw = sum(r["industry_code"] is not None for r in rows)
    nidx = sum(v is not None for v in meta["indices"].values())
    return dict(
        date=meta["date"],
        equity_schema_version=meta["equity_schema_version"],
        archive_sha256=sha,
        primary_source=meta["source"],
        raw_package_sha256=meta["source_sha256"],
        turnover_known=sum(r["turnover_rate"] is not None for r in rows),
        universe_count=len(rows),
        active=active,
        expected_active=expected,
        quote_coverage=active / expected if expected else None,
        no_trade=no_trade,
        missing=missing,
        industry_known=sw,
        industry_coverage=sw / len(rows),
        indices_known=nidx,
        index_coverage=nidx / len(INDEX),
        concept_expected=known,
        concept_coverage=sum(r.get("pct") is not None for r in concept) / known if known else None,
        anomalies=meta["anomalies"],
        failures=failures + verification["errors"],
        verification=verification,
    )
