"""Fixed-weight, rolling chronological evaluation. The signal at t sees no t+1 observation."""

from collections import defaultdict
from statistics import mean
import pandas as pd
from equity_chains import compound

HORIZONS = (1, 3, 5, 10)


def forward(days, i, key, n):
    if i + n >= len(days):
        return None
    return compound([days[j]["by_id"].get(key, {}).get("return_pct") for j in range(i + 1, i + n + 1)])


def portfolios(day):
    groups = defaultdict(list)
    for r in day["by_id"].values():
        if r["score"] is not None:
            groups[r["factor_group"]].append(r)
    return {k: sorted(g, key=lambda r: (-r["score"], r["id"])) for k, g in groups.items() if len(g) >= 10}


def summarize(rows):
    out = {}
    for n in HORIZONS:
        stats = {}
        for key in ("top", "bottom", "spread", "rank_ic"):
            values = [x["forward"][str(n)][key] for x in rows if x["forward"][str(n)][key] is not None]
            stats[key] = dict(n=len(values), mean=mean(values) if values else None)
        out[str(n)] = stats
    obs = [r["persistence_1d"] for r in rows if r["persistence_1d"] is not None]
    out["top5_retained_next_day"] = dict(n=len(obs), mean=mean(obs) if obs else None)
    return out


def replay(days, provenance, model):
    # Use a common cohort with all ten forward sessions observable. The longest score input is 20 days.
    end_exclusive = max(0, len(days) - max(HORIZONS))
    start = max(20, end_exclusive - 60)
    results = []
    for i in range(start, end_exclusive):
        day = days[i]
        for group, ordered in portfolios(day).items():
            keys = [r["id"] for r in ordered]
            top, bottom = keys[:5], keys[-5:]
            nxt = portfolios(days[i + 1]).get(group, []) if i + 1 < len(days) else []
            result = dict(
                date=day["date"],
                group=group,
                top=top,
                bottom=bottom,
                regime=day["regime"],
                persistence_1d=len(set(top) & {r["id"] for r in nxt[:5]}) / 5 if nxt else None,
                forward={},
            )
            for n in HORIZONS:
                values = {k: forward(days, i, k, n) for k in keys}

                def team(codes):
                    return (
                        mean(values[k] for k in codes)
                        if all(values[k] is not None for k in codes)
                        else None
                    )

                a, b = team(top), team(bottom)
                complete = [r for r in ordered if values[r["id"]] is not None]
                ic = None
                if len(complete) >= 3:
                    x = pd.Series([r["score"] for r in complete]).rank()
                    y = pd.Series([values[r["id"]] for r in complete]).rank()
                    if x.nunique() > 1 and y.nunique() > 1:
                        ic = float(x.corr(y))
                result["forward"][str(n)] = dict(
                    top=a,
                    bottom=b,
                    spread=a - b if a is not None and b is not None else None,
                    rank_ic=ic,
                    ic_count=len(complete),
                )
            results.append(result)
    folds = []
    for pos in range(start, end_exclusive, 20):
        end = min(pos + 19, end_exclusive - 1)
        left, right = days[pos]["date"], days[end]["date"]
        folds.append(
            dict(
                prior_start=days[max(0, pos - 60)]["date"],
                prior_end=days[pos - 1]["date"],
                test_start=left,
                test_end=right,
                metrics=summarize([r for r in results if left <= r["date"] <= right]),
            )
        )
    return dict(
        score_version=model["version"],
        weights=model["weights"],
        provenance=provenance,
        evaluation="固定权重的历史滚动样本外回放；本次定义的研究篮子，非当年实时策略。未拟合参数，未含交易费用。",
        signal_dates=sorted({r["date"] for r in results}),
        observations=results,
        folds=folds,
        summary=summarize(results),
        by_regime={
            v: summarize([r for r in results if r["regime"] == v])
            for v in sorted({r["regime"] for r in results})
        },
    )
