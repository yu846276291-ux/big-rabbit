"""US-only configuration and the point-in-time collection universe."""

import json
from pathlib import Path

from .collector import BENCHMARKS, MACRO, symbol

CONFIG = Path(__file__).resolve().parents[1] / "config/us_industry_chains.json"
METADATA = CONFIG.with_name("us_custom_securities.json")
MARKET_EXTRAS = {"GC=F", "CL=F", "UST2", "UST10"}
FACTORS = {
    "excess3",
    "excess5",
    "excess10",
    "excess20",
    "breadth",
    "activity",
    "core_return",
    "lead_frequency",
}


def settings(path=CONFIG):
    cfg = json.loads(path.read_text(encoding="utf8"))
    ids = set()
    for row in cfg["chains"]:
        members = row["symbols"]
        if (
            row["id"] in ids
            or not all(row[k] for k in ("id", "name", "en", "parent", "description", "core"))
            or not isinstance(row["enabled"], bool)
            or len(members) != len(set(members))
            or not set(row["core"]) <= set(members)
            or any(symbol(s) != s for s in members)
        ):
            raise ValueError(f"产业链配置错误 {row['id']}")
        ids.add(row["id"])
    if any(
        not set(group) <= ids or len(set(group)) != len(group) or len(group) < 2 for group in cfg["pairs"]
    ):
        raise ValueError("对比组无效")
    weights = cfg["weights"]
    if set(weights) != FACTORS or min(weights.values()) <= 0 or abs(sum(weights.values()) - 100) > 1e-6:
        raise ValueError("评分权重配置错误")
    if any(
        symbol(s) != s or not r["name"] or not isinstance(r["enabled"], bool)
        for mapping in (cfg["themes"], cfg["sectors"])
        for s, r in mapping.items()
    ):
        raise ValueError("ETF 配置错误")
    cfg["chains"] = [r for r in cfg["chains"] if r["enabled"]]
    return cfg


def active_etfs(mapping):
    return {s: row["name"] for s, row in mapping.items() if row["enabled"]}


def collection_plan(index_members, cfg):
    metadata = json.loads(METADATA.read_text(encoding="utf8"))["stocks"]
    stocks = {s: dict(r, chains=[]) for s, r in index_members.items()}
    for chain in cfg["chains"]:
        for s in chain["symbols"]:
            info = metadata.get(s, {})
            row = stocks.setdefault(
                s, {"name": info.get("name", s), "sector": info.get("sector"), "chains": []}
            )
            row["sector"] = row.get("sector") or info.get("sector")
            row["chains"].append(chain["id"])
    themes = active_etfs(cfg["themes"])
    symbols = sorted(
        set(stocks)
        | set(BENCHMARKS)
        | set(active_etfs(cfg["sectors"]))
        | set(themes)
        | set(MACRO)
        | MARKET_EXTRAS
    )
    return stocks, themes, symbols


def archived_plan(day, cfg):
    """Reconstruct the original stock, basket and ETF membership for a V2 date."""
    universe = {s: {"name": r["name"], "sector": r["sector"]} for s, r in day["stocks"].items()}
    for s in day["stock_missing"]:
        universe[s] = {"name": s, "sector": None}
    chains = []
    for row in day["industry_chains"]:
        members = {s for s, r in day["stocks"].items() if row["id"] in r["chains"]}
        members.update(row["missing"])
        if (
            len(members) != row["expected"]
            or not set(row["core"]) <= members
            or not members <= universe.keys()
        ):
            raise ValueError(f"历史产业链成分快照不完整 {row['id']}")
        chains.append(
            {"id": row["id"], "name": row["name"], "core": row["core"], "symbols": sorted(members)}
        )
    if len(universe) != day["universe_size"]:
        raise ValueError("历史股票池成分快照不完整")
    pinned = dict(cfg, chains=chains)
    for key in ("themes", "sectors"):
        pinned[key] = {r["symbol"]: {"name": r["name"], "enabled": True} for r in day[key]}
    stocks, themes, symbols = collection_plan(universe, pinned)
    return pinned, stocks, themes, symbols, day["universe_sources"]
