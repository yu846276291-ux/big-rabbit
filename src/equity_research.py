"""Daily style, stock screens and point-in-time baskets from verified disk archives."""

from collections import defaultdict
import json
from pathlib import Path

import pandas as pd
from equity_backtest import replay
from equity_chains import basket, difference, finish
from equity_indicators import indicators, matrices
from equity_sources import INDEX
from equity_store import day_path, digest, read_day, save_json

ROOT = Path(__file__).resolve().parents[1]


def native(x):
    return None if pd.isna(x) else round(float(x), 8)


def style_at(frame, idx, prior):
    ret = frame["pct_1d"].dropna()
    shares = {}
    for n in (20, 60):
        s = frame[f"above_ma{n}"].dropna()
        shares[f"above_ma{n}"] = dict(n=len(s), pct=native(100 * s.mean()))
        for key in ("high", "low"):
            v = frame[f"{key}{n}"].dropna()
            shares[f"{key}{n}"] = dict(n=len(v), count=int(v.sum()) if len(v) else None)
    adv = native(100 * (ret > 0).mean())
    pts = {k: (idx.get(k) or {}).get("pct_chg") for k in INDEX}
    spreads = {
        a + "-" + b: difference(pts[a], pts[b])
        for a, b in (("000300", "000852"), ("000016", "932000"), ("399006", "000300"), ("000688", "000300"))
    }
    bench = pts["000300"]
    readings = []
    if bench is not None and adv is not None:
        readings.append(
            "沪深300上涨、多数个股下跌"
            if bench > 0 and adv < 50
            else "指数上涨获多数个股确认"
            if bench > 0 and adv > 50
            else "沪深300及上涨面未同时走强"
        )
    for pair, positive, negative in (
        ("000300-000852", "大盘相对领先", "小盘相对领先"),
        ("399006-000300", "创业板相对领先", "创业板相对落后"),
        ("000688-000300", "科创50相对领先", "科创50相对落后"),
    ):
        value = spreads[pair]
        if value:
            readings.append(positive if value > 0 else negative)
    if prior is not None and adv is not None:
        readings.append("上涨面扩大" if adv > prior else "上涨面收窄" if adv < prior else "上涨面持平")
    return dict(
        active=len(ret),
        advancing_pct=adv,
        median_pct=native(ret.median()),
        dispersion_pct=native(ret.std(ddof=0)),
        spreads_pp=spreads,
        indices=idx,
        signals=readings,
        **shares,
    )


def screens(frame, names, core):
    ret, vol = frame["pct_1d"], frame["rvol20"]
    rules = {
        "放量上涨": (ret >= 5) & (vol >= 1.5),
        "放量下跌": (ret <= -5) & (vol >= 1.5),
        "20日新高": frame["high20"] == 1,
        "60日新高": frame["high60"] == 1,
        "20日新低": frame["low20"] == 1,
        "量价背离": (frame["high20"] == 1) & (vol < 0.75),
        "核心股异动": ret.index.isin(core) & (ret.abs() >= 5),
    }
    out = {}
    for label, mask in rules.items():
        selected = frame.loc[mask.fillna(False)].sort_values("amount", ascending=False)
        if label in ("放量上涨", "放量下跌"):
            measured = (ret.notna() & vol.notna()).sum()
        elif label == "核心股异动":
            measured = ret[ret.index.isin(core)].count()
        elif label == "量价背离":
            measured = (frame["high20"].notna() & vol.notna()).sum()
        else:
            measured = frame[
                {"20日新高": "high20", "60日新高": "high60", "20日新低": "low20"}[label]
            ].count()
        out[label] = dict(
            eligible=int(measured),
            count=len(selected) if measured else None,
            top=[
                dict(
                    code=k,
                    name=names[k],
                    pct=native(r.pct_1d),
                    rvol=native(r.rvol20),
                    amount=native(r.amount),
                )
                for k, r in selected.head(10).iterrows()
            ],
        )
    return out


def analyse(root, calendar, target, *, daily=False, export=None):
    day = str(target)
    dates = [str(d) for d in calendar if str(d) <= day][-120:]
    root = Path(root)
    cfgpath = ROOT / "config/a_share_chains.json"
    modelpath = ROOT / "config/a_share_scoring.json"
    cfg = json.loads(cfgpath.read_bytes())
    model = json.loads(modelpath.read_bytes())
    config_hashes = {p.name: digest(p.read_bytes().replace(b"\r\n", b"\n")) for p in (cfgpath, modelpath)}
    if daily and not export:
        dest = root / "data/a_share_analysis" / (day + ".json")
        if dest.exists():
            old = json.loads(dest.read_bytes())
            window = {
                d: digest(day_path(root, d).read_bytes()) if day_path(root, d).exists() else None
                for d in dates[-60:]
            }
            if old.get("source_window") == window and old.get("config_hashes") == config_hashes:
                return
    raw_hashes = {}
    indices = {}
    members_by_day = {}
    names_by_day = {}
    frames = []
    codes = {m["code"] for c in cfg["chains"] for m in c["members"]}
    for d in dates:
        if not day_path(root, d).exists():
            continue
        meta, rows, raw_hashes[d] = read_day(root, d)
        indices[d] = meta["indices"]
        members_by_day[d] = {r["code"]: r for r in rows if r["code"] in codes}
        names_by_day[d] = {r["code"]: r["name"] for r in rows}
        active = [r for r in rows if r["status"] == "traded"]
        frames.append(
            pd.DataFrame.from_records(
                active, columns=["date", "code", "close", "high", "low", "volume", "amount", "pct_chg"]
            )
        )
    if day not in raw_hashes:
        raise ValueError(f"{day} 缺少逐股原始归档")
    dates = [d for d in dates if d >= min(raw_hashes)]
    raw = matrices(frames, dates)
    metrics = indicators(raw)
    history = defaultdict(list)
    records = []
    prior = None
    for i, d in enumerate(dates):
        idx = indices.get(d, {})
        chains = [
            basket(c, d, members_by_day.get(d, {}), history[c["id"]], idx, model) for c in cfg["chains"]
        ]
        finish(chains, history, model)
        bench = (idx.get("000300") or {}).get("pct_chg")
        regime = "未知" if bench is None else ("沪深300上涨" if bench > 0 else "沪深300非上涨")
        records.append(dict(date=d, by_id={r["id"]: r for r in chains}, regime=regime))
        if d not in raw_hashes:
            prior = None
            continue
        ret = metrics["pct_1d"].loc[d].dropna()
        if daily and d != day:
            prior = native((ret > 0).mean() * 100)
            continue
        frame = pd.DataFrame({k: v.loc[d] for k, v in metrics.items()})
        frame["amount"] = raw["amount"].loc[d]
        if export and d == day:
            frame.dropna(subset=["amount"]).to_csv(export, index_label="code")
        core = {m["code"] for r in chains for m in r["members"] if m["role"] == "core"}
        style = style_at(frame, idx, prior)
        prior = style["advancing_pct"]
        window = {s: raw_hashes.get(s) for s in dates[max(i - 59, 0) : i + 1]}
        entry = dict(
            date=d,
            config_hashes=config_hashes,
            score_version=model["version"],
            chain_version=cfg["version"],
            source_window=window,
            style=style,
            chains=chains,
            alerts=screens(frame, names_by_day[d], core),
        )
        dest = root / "data/a_share_analysis" / (d + ".json")
        if dest.exists():
            old = json.loads(dest.read_bytes())["source_window"]
            if any(h and not window.get(k) for k, h in old.items()):
                continue  # A shorter or gapped replay cannot replace a longer valid analysis.
        save_json(dest, entry)
    if not daily:
        provenance = dict(
            archive_sha256=raw_hashes,
            config_sha256=config_hashes,
            calendar=dates,
            configuration_defined_on=cfg["research_defined_on"],
        )
        dest = root / "data/a_share_research" / (day + ".json")
        if dest.exists():
            previous = json.loads(dest.read_bytes())["provenance"]["archive_sha256"]
            if previous.keys() - raw_hashes.keys():
                raise ValueError("回测输入日期减少，保留已有结果")
        save_json(dest, replay(records, provenance, model))
