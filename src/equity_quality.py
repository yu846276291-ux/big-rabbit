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


TENCENT = "腾讯带日期收盘快照"
SINA = "新浪不复权日线"


def tolerances(r):
    return {
        "close": 0.011,
        "pct_chg": 0.031,
        "amount": max(10000, (r.get("amount") or 0) * 0.002),
        "volume": max(100, (r.get("volume") or 0) * 0.001),
    }


def compare(r, obs):
    tolerance = tolerances(r)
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


def verification_gate(v):
    """Judge dated, per-stock observations, including V2 archives without saved tolerances."""
    checks = v.get("checks", [])
    target = v.get("target", 0)
    reasons = list(v.get("errors", []))
    details = []
    per_source = defaultdict(int)
    observed = passed = full = fields = bad_fields = bad_stocks = compared = 0
    sina_compared = sina_passed = sina_fields = sina_bad = 0
    for c in checks:
        code, delta, ref = c["code"], c["delta"], c["reference"]
        source = c.get("source", v["source"])
        read = any(value is not None for value in ref.values())
        observed += read
        per_source[source] += read
        compared += bool(delta)
        fields += len(delta)
        # Archived delta = secondary - primary. Use the same primary-based tolerance as compare().
        primary = {k: ref[k] - d for k, d in delta.items()}
        limits = tolerances(primary)
        bad = set(c["failed"]) | {k for k, d in delta.items() if abs(d) > limits[k]}
        for k in sorted(bad):
            details.append(f"{code} {k} 差值 {delta[k]:+}，允许 ±{limits[k]:.12g}")
        ok = bool(delta) and not bad
        complete = ok and delta.keys() == limits.keys()
        passed += ok
        full += complete
        bad_stocks += bool(bad)
        bad_fields += len(bad)
        if c.get("error"):
            reasons.append(f"{code} 接口异常 {c['error']}")
        if source == TENCENT:
            if not complete:
                missing = sorted(limits.keys() - delta.keys())
                reasons.append(f"{code} 腾讯" + ("缺少 " + ",".join(missing) if missing else "字段超差"))
        elif source == SINA:
            sina_compared += bool(delta)
            sina_passed += ok
            sina_fields += len(delta)
            sina_bad += len(bad)
        else:
            reasons.append(f"{code} 未识别核验来源 {source}")
    if len({c["code"] for c in checks}) != target or len(checks) != target:
        reasons.append("计划样本与唯一股票明细数量不符")
    if observed < 50 or compared < 50:
        reasons.append(f"独立读数 {observed}、可比股票 {compared}，最低各需 50 只")
    if len(per_source) > 1:
        for source, n in per_source.items():
            if n < 50:
                reasons.append(f"{source}独立读数 {n}/50，不跨来源拼足样本")
    # 2026-06-16..12-09: 119 Sina days; 111 perfect, eight with one volume mismatch.
    # Worst observed daily pass fractions: 63/64 stocks and 189/190 available fields.
    if sina_compared and (sina_passed * 64 < sina_compared * 63
                          or (sina_fields - sina_bad) * 190 < sina_fields * 189):
        reasons.append("新浪低于历史单日门槛（可比股票 63/64、可比字段 189/190）")
    reasons = list(dict.fromkeys(reasons))
    return dict(source=v.get("source", "未取得"), target=target, observed=observed, compared=compared,
                passed=passed, full=full, fields=fields, passed_fields=fields-bad_fields,
                bad_stocks=bad_stocks, details=details, reasons=reasons, ok=not reasons)


def quality_gate(q):
    gate = verification_gate(q.get("verification", {}))
    if (q.get("quote_coverage") or 0) < .95:
        gate["reasons"].append("主行情有效报价覆盖率低于 95%")
    if not q.get("verification"):
        gate["reasons"].extend(q.get("failures") or ["缺少独立核验记录"])
    gate["ok"] = not gate["reasons"]
    return gate


def gate_summary(g):
    def rate(n, total):
        return f"{n}/{total}（{n/total:.2%}）" if total else "0/0（无可比样本）"
    verdict = "通过 · 满足来源门槛"
    if g["details"]:
        verdict += "，有超差记录，见上述明细"
    if not g["ok"]:
        verdict = "失败 · " + "；".join(g["reasons"])
    return "\n".join([
        f"独立核验来源 {g['source']}，目标 {g['target']}，成功读取 {g['observed']}。",
        f"实际字段比对 {g['fields']} 项，通过 {rate(g['passed_fields'], g['fields'])}；"
        f"可比股票通过 {rate(g['passed'], g['compared'])}；四字段齐全通过 {g['full']} 只。",
        f"超差 {g['bad_stocks']} 只 / {len(g['details'])} 项。",
        *g["details"], "最终判定 " + verdict,
    ])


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


def counts(checks):
    observed = sum(any(value is not None for value in c["reference"].values()) for c in checks)
    compared = sum(bool(c["delta"]) for c in checks)
    passed = sum(c["status"] in ("partial", "verified") for c in checks)
    return dict(observed=observed, passed=passed, full=sum(c["status"] == "verified" for c in checks),
                pass_rate=passed / compared if compared else None)


def verify(root, rows, day, today, core, previous=None):
    targets = sample(rows, day, core)
    errors = []
    fetch_time = clock()
    if day == today:
        source = TENCENT
        try:
            obs = tencent(targets, day)
        except Exception as exc:
            errors.append(type(exc).__name__)
            obs = {}
        checks = [compare(r, obs.get(r["code"], {})) for r in targets]
    else:
        source = SINA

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
    return dict(
        check_version=2,
        source=source,
        collected_at=fetch_time,
        target=len(checks),
        **counts(checks),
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
    fresh.update(counts(checks))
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
