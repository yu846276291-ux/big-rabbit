"""Three views of one decision. Only derived, current observations leave private storage."""

from collections import Counter
from html import escape
import json
from pathlib import Path
from jsonschema import Draft202012Validator
from .charts import svg
from .data import UNIVERSE, RULES, ROOT, CONFIG_HASH, encode
from .engine import clean
from .signals import DONE
from .forward_log import failure

SCHEMA = Draft202012Validator(json.loads((ROOT / "docs/us-technical.schema.json").read_bytes()))
MARKET = dict(up="上涨", down="下跌", range="震荡", repair="修复", unknown="数据不足")
NAMES = dict(
    A="强势回踩",
    B20="20 日突破",
    B55="55 日突破",
    C="布林收口",
    D="底背离",
    E="相对强势",
    break50="放量破 MA50",
    break20="放量破前低",
    rebound20="反抽前低失败",
    rebound50="反抽 MA50 失败",
    drop="放量大跌",
    middle="放量破中轨",
    stall="高位滞涨",
    decay="均线恶化",
    hot="过热",
    reject="反弹受阻",
    top="顶背离",
)
STATUS = dict(
    near="接近",
    candidate="候选",
    confirmed="确认",
    active="持续",
    expired="到期",
    invalid="失效",
    target="达标",
    released="解除",
    pending="待核验",
)
REASON = dict(
    no_setup="无形态",
    missing="缺指标",
    risk="风险过高",
    severe="严重否决",
    away="已远离",
    waiting="尚未确认",
    candidate="候选分",
    observe="观察分",
    low="低分",
    daily_cap="日限额",
    chain_cap="主链限额",
    quality="数据不足",
    conflict="风险冲突",
)
FIELDS = "Close ma5 ma10 ma20 ma50 ma200 slope5 slope20 slope50 trend20 trend50 stack dif dea hist hist_delta rsi A atr atr_ratio upper lower width width_cut rvol volume_change amount_change amount_vs_mean dist20 hi20 lo20 hi55 lo55 hi252 lo252 week_date week_close week_ma ret5 ret20 ret60 outdays".split()


def num(v):
    return "—" if v is None else f"{v:.2f}"


def etfs(d):
    out = {}
    for group in ("markets", "sectors", "themes"):
        rows = []
        for s, name in UNIVERSE[group].items():
            x = d["rows"].get(s, {})
            events = d["results"].get(s, {}).get("events", [])
            rows.append(
                clean(
                    dict(
                        symbol=s,
                        name=name,
                        **{k: x.get(k) for k in ("ret5", "ret20", "ret60", "trend20", "trend50", "rvol")},
                        signals=[e["key"] for e in events if e["state"] not in DONE],
                    )
                )
            )
        for n in [5, 20, 60]:
            ordered = sorted(
                (r for r in rows if r[f"ret{n}"] is not None), key=lambda r: (-r[f"ret{n}"], r["symbol"])
            )
            for i, r in enumerate(ordered):
                r[f"rank{n}"] = i + 1
        out[group] = sorted(rows, key=lambda r: r.get("rank20", 1000))
    return out


def primary(r):
    ev = r["events"]
    if r["veto"] or r["risk"] >= RULES["selection"]["risk"]:
        return next(
            (e for e in ev if e["key"].startswith("F:break") or e["state"] == "invalid"),
            next((e for e in ev if e["direction"] < 0), None),
        )
    return next(
        (e for e in ev if e["key"] == r["main"]), next((e for e in ev if e["state"] not in DONE), None)
    )


def event_label(e):
    if not e:
        return "暂无"
    label = NAMES[e["key"].removeprefix("F:")]
    if e["key"] == "A" and e["ref"].get("dry"):
        label = ("首次" if e["ref"].get("number") == 1 else "") + "缩量回踩"
    if e["family"] == "B" and e["ref"].get("platform"):
        label += "平台"
    if e["subtype"] == "retest":
        label += "回测"
    return label + " · " + STATUS[e["state"]]


def detail(d, s, groups):
    r = d["results"][s]
    m = UNIVERSE["stocks"][s]
    x = d["rows"][s]
    e = primary(r)
    summary = {}
    for other in r["peer"].get("others", []):
        v = d["rows"][other]
        summary[other] = dict(
            excess=v["QQQ20"], dist20=v["dist20"], rvol=v["rvol"], main=d["results"][other]["main"]
        )
    bench = {
        b: {k: x.get(b + k) for k in ("5", "20", "60", "20_delta")}
        for b in ("SPY", "QQQ", "IWM", m["sector"], m["theme"])
        if b
    }
    active = []
    for a in r["events"]:
        small = {
            k: v
            for k, v in a.items()
            if k not in ("history", "trigger", "confirm_snapshot", "start", "confirmed", "touched")
        }
        small["ref"] = {k: v for k, v in a["ref"].items() if k != "strength"}
        if a.get("direction") == 0:
            small["ref"]["stop"] = None
        small["failure_code"] = failure(a)
        small["levels"] = {
            k: a.get("levels", {}).get(k)
            for k in ("lower", "upper", "support", "resistance", "invalid", "away")
        }
        small["failure"] = {
            "undirected": "尚未选向，到期结束",
            "below_stop_or_heavy_ma50_break": "收盘低于冻结失效线或放量有效跌破 MA50",
            "below_stop_or_relative_release": "收盘低于冻结失效线或相对强势条件解除",
            "release": "条件不再命中且收复失效线，或连续解除",
            "below_stop": "收盘低于冻结失效线",
            "above_stop": "收盘高于冻结失效线",
        }[small["failure_code"]]
        small["unmet"] = [] if a["state"] not in ("candidate", "near", "pending") else [a["next"]]
        if a["family"] == "B" and a["state"] == "near":
            threshold = x["hi" + a["key"][1:]]
            small["unmet"] = [
                label
                for label, met in (
                    ("close_above_previous_high", x["Close"] > threshold),
                    ("rvol", x["rvol"] >= RULES["B"]["volume"]),
                )
                if not met
            ]
        if a["key"] == "A" and a["ref"].get("strength"):
            small["prior"] = {
                k: a["ref"]["strength"].get(k)
                for k in ("date", "Close", "ma20", "ma50", "slope20", "QQQ20", "sector20")
            }
        active.append(small)
    hist = {}
    if e:
        phase = "confirm" if e["confirm_day"] else "candidate"
        key = f"stock/{phase}/{e['direction']}/{e['key']}/{d['market']['state']}"
        hist = {k: groups.get(key, {}).get(k) for k in ("mature", "mean", "win_rate", "small", "ci95")}
        hist["group"] = key
    return clean(
        dict(
            **{k: v for k, v in r.items() if k != "events"},
            events=active,
            name=m["name"],
            industry=m["industry"],
            tags=m["tags"],
            etf=m["sector"],
            theme=m["theme"],
            values={k: x.get(k) for k in FIELDS},
            benchmark=bench,
            comparisons=summary,
            history=hist,
            reason=event_label(e),
            next=e["next"] if e else "等待新形态",
            levels=e.get("levels", {}) if e else {},
            chart=f"us_technical_latest.html#chart-{s}" if s in d["lists"]["ai"] else None,
        )
    )


def brief(study):
    if not study:
        return {}
    keys = ("mature", "mean", "median", "win_rate", "small", "ci95", "commission", "slippage", "pending")

    def shrink(stats):
        return {k: stats.get(k) for k in keys}

    out = {}
    for h, x in study["horizons"].items():
        v = {k: shrink(x[k]) for k in ("all_long", "focus", "first_pick", "bearish")}
        hold = x["holdout"]
        v.update(
            folds=x["folds"],
            holdout=dict(
                test_start=hold["test_start"],
                test_end=hold["test_end"],
                first_pick=shrink(hold["first_pick"]),
            )
            if hold
            else None,
        )
        out[h] = v
    return {k: v for k, v in study.items() if k not in ("horizons", "seconds")} | {"horizons": out}


# Presentation only. This index must never feed score(), select() or replay().
CLUSTERS = {
    "半导体": {"芯片设计", "存储", "半导体设备", "晶圆与封装"},
    "光通信": {"光通信", "光学材料", "高速互联"},
    "云计算及AI基础设施": {"云计算", "算力托管", "服务器", "企业存储", "电力基础设施"},
}
FACETS = {
    "pullback": "强势股回踩",
    "first_dry": "首次缩量回踩",
    "platform": "平台突破形态（含未确认）",
    "breakout": "普通突破形态（含未确认）",
    "retest": "突破后回踩",
    "squeeze": "布林收口待选向",
    "expansion": "布林扩张",
    "reversal": "动量反转",
    "relative": "相对强势",
    "candidate_70": "70–79 分形态",
    "early": "尚待确认",
    "confirmed": "正向确认或持续",
    "risk": "风险及偏空",
    "invalid": "当日失效",
    "pending": "数据待核验",
}


def full_scan(details, focus):
    groups = {k: set() for k in FACETS}
    for s, r in details.items():
        if r["veto"] or r["risk"] >= RULES["selection"]["risk"]:
            groups["risk"].add(s)
        if r["missing"]:
            groups["pending"].add(s)
        for e in r["events"]:
            state, family = e["state"], e["family"]
            if state in DONE or state == "pending":
                if state in ("invalid", "pending"):
                    groups[state].add(s)
                continue
            if family == "F" or e["direction"] < 0:
                groups["risk"].add(s)
            if family in "ABCD" and e["direction"] >= 0:
                groups["early" if state in ("near", "candidate") else "confirmed"].add(s)
                if 70 <= r["patterns"].get(e["key"], {}).get("total", 0) < 80:
                    groups["candidate_70"].add(s)
            if family == "A":
                groups["pullback"].add(s)
                if e["ref"].get("dry") and e["ref"].get("number") == 1:
                    groups["first_dry"].add(s)
            elif family == "B":
                groups["platform" if e["ref"].get("platform") else "breakout"].add(s)
                if e.get("retest_day"):
                    groups["retest"].add(s)
            elif family == "C":
                groups["expansion" if e["direction"] else "squeeze"].add(s)
            elif family in ("D", "E"):
                groups["reversal" if family == "D" else "relative"].add(s)

    exposures = {}
    clusters = {**CLUSTERS, "跨链AI硬件与云": set.union(*CLUSTERS.values())}
    for label, chains in clusters.items():
        members = {s for s, r in details.items() if r["chain"] in chains}
        chosen = sorted(members.intersection(focus))
        setups = sorted(members & (groups["early"] | groups["confirmed"]))
        exposures[label] = dict(
            focus=chosen, setups=setups, alert=len(chosen) >= 2, watch_overlap=len(setups) >= 2
        )
    return dict(
        symbols=sorted(details),
        unavailable=sorted(set(UNIVERSE["stocks"]) - set(details)),
        groups={k: sorted(v) for k, v in groups.items()},
        clusters=exposures,
    )


def ai_overview(doc):
    index = doc["ai_scan"]
    rows = [
        "## AI 全量形态索引",
        f"已扫描 {len(index['symbols'])} 只，有形态即可列示。各组可重叠，含尚未确认、已远离或存在风险的个股。分数不是入选顺序。",
    ]
    for k, label in FACETS.items():
        rows.append(f"**{label}** · " + " ".join(index["groups"][k] or ["无"]))
    rows.append("### 集中度提示")
    for label, c in index["clusters"].items():
        warning = "重点重叠" if c["alert"] else "形态重叠" if c["watch_overlap"] else "未集中"
        rows.append(
            f"{label} · {warning} · 重点 {' '.join(c['focus']) or '无'} · 正向及候选 {len(c['setups'])} 只"
        )
    rows.append("按主链归类，跨链组与前三组有重叠。共同产业敞口不等同于测得的价格相关性。")
    return rows


def build(d, run_id, generated, study, groups):
    lists = d["lists"]
    rank = []
    for s in lists["rank"]:
        r = d["results"][s]
        rank.append(
            dict(
                **{
                    k: r[k]
                    for k in ("symbol", "chain", "trend", "opportunity", "risk", "excluded", "main", "band")
                },
                signals=[e["key"] for e in r["events"] if e["state"] not in DONE],
            )
        )
    names = set(lists["rank"])
    details = {s: detail(d, s, groups) for s in sorted(names)}
    cfg = {k: v for k, v in RULES.items() if k not in ("data", "research", "report")}
    return clean(
        dict(
            schema_version="1.1",
            origin="reconstruction",
            ai_scan=full_scan(details, lists["focus"]),
            holdout_observed=True,
            as_of_et=d["date"],
            generated_at_bj=generated,
            run_id=run_id,
            status=d["coverage"]["status"],
            coverage=d["coverage"],
            rules_version=RULES["version"],
            universe_version=UNIVERSE["version"],
            effective_et=UNIVERSE["effective_et"],
            config_hash=CONFIG_HASH,
            market=d["market"],
            etfs=etfs(d),
            opportunities=lists["focus"],
            watchlist=lists["watch"],
            risks=lists["alerts"],
            risk_rank=lists["risk_rank"],
            changes=d["changes"],
            ai_candidates=lists["ai"],
            backtest_summary=brief(study),
            ranking=rank,
            thresholds=cfg,
            securities=details,
            near=lists["near"],
            away=lists["away"],
            bearish=lists["bearish"],
            risk_detail={
                s: dict(
                    points=r["risk"],
                    parts=r["risk_parts"],
                    events=[
                        dict(
                            key=e["key"],
                            state=e["state"],
                            line=e["ref"]["line"],
                            stop=e["ref"]["stop"],
                            next=e["next"],
                        )
                        for e in r["events"]
                        if e["direction"] < 0 and e["state"] not in DONE
                    ],
                )
                for s, r in d["results"].items()
                if s in UNIVERSE["stocks"] and (r["risk"] or s in lists["bearish"])
            },
        )
    )


def reasons(r):
    return "、".join(REASON[k] for k in r["excluded"]) or "入选"


def overview(doc):
    cov = doc["coverage"]

    def count(k):
        t = cov[k]
        return f"{t['received']}/{t['expected']} ({100 * t['ratio']:.1f}%)"

    exclusions = Counter(REASON[k] for r in doc["ranking"] for k in r["excluded"])
    lead = (
        "优先看 " + " · ".join(doc["opportunities"])
        if doc["opportunities"]
        else "今日无重点机会 · " + "、".join(f"{n} {v}" for n, v in exclusions.most_common(3))
    )
    changes = doc["changes"]

    def changed(state):
        return (
            " ".join(
                v["symbol"] + "/" + v["key"]
                for v in changes
                if v["state"] == state and (state != "confirmed" or v["before"] in ("candidate", "near"))
            )
            or "无"
        )

    market = doc["market"]
    return [
        lead,
        "前瞻记录" if doc["origin"] == "forward" else "历史重建或预演 · 不计入前瞻",
        f"美东 {doc['as_of_et']} · 北京 {doc['generated_at_bj'][:16].replace('T', ' ')} · {doc['status']}",
        f"个股 {count('stocks')} · ETF {count('etfs')}",
        "转确认 " + changed("confirmed"),
        "失效 " + changed("invalid"),
        "风险 " + " ".join(doc["risks"] or ["无"]),
        f"市场 {MARKET[market['state']]} · 行业 / 池内站上 MA20 比例 {num(market['sectors']['above'])} / {num(market['stocks']['above'])}",
        "数据不足 " + "、".join(f"{s} {v}" for s, v in cov["missing"].items())
        if cov["missing"]
        else "当日行情齐全",
    ]


def explanation(r):
    p = r["levels"]
    peer = next(iter(r["peer"].get("others", [])), None)
    text = f"{r['reason']}，收 {num(r['values']['Close'])}，趋势 / 机会 / 风险 {r['trend']:.0f} / {r['opportunity']:.0f} / {r['risk']:.0f}。{r['next']}。支撑 {num(p.get('support'))}，压力 {num(p.get('resistance'))}，失效线 {num(p.get('invalid'))}。"
    if peer:
        text += f"20 日对 {peer} 差 {num(r['peer']['gap'])} pp，同链 {r['peer']['n']} 只。"
    if r["peer"].get("small"):
        text += "同行小样本。"
    if peer:
        other = r["comparisons"][peer]
        text += f"距 MA20 {num(r['values']['dist20'])}A，对方 {num(other['dist20'])}A。量比 {num(r['values']['rvol'])} / {num(other['rvol'])}。"
    return text


def research_text(doc):
    m = doc["backtest_summary"]
    h = str(RULES["research"]["summary_h"])
    if not m.get("horizons"):
        return "尚无同版本、截至当日的历史统计。"
    t = m["horizons"][h]
    p = t["first_pick"]
    hold = t["holdout"]
    test = hold["first_pick"] if hold else {}
    return f"规则 {doc['rules_version']} · 重建截至 {m['last']} · 首次入选，次日开盘至第 {h} 日收盘，双边成本 {num(p.get('commission', 0) + p.get('slippage', 0))} pp。成熟 {p['mature']}，平均净收益 {num(p['mean'])}%，末折 {test.get('mature', 0)} 例、{num(test.get('mean'))}%。末折已用于诊断，不能再作全新独立验证。固定池有幸存者偏差，样本重叠，分数不代表概率。"


SECTIONS = [
    ("opportunities", "重点机会"),
    ("near", "临近触发"),
    ("watchlist", "持续跟踪"),
    ("away", "已远离"),
    ("risk_rank", "风险预警"),
]


def markdown(doc):
    lines = ["# 美股技术面雷达", "", *overview(doc)]
    lines += ai_overview(doc)
    lines += ["## 市场与板块"]
    for g, title in (("markets", "市场"), ("sectors", "行业"), ("themes", "主题")):
        rows = doc["etfs"][g]
        lines += [
            f"**{title}** · 20 日领先 "
            + " / ".join(f"{r['symbol']} {num(r['ret20'])}%" for r in rows[:3])
            + " · 落后 "
            + " / ".join(r["symbol"] for r in rows[-2:])
        ]
    for k, title in SECTIONS:
        lines += [f"## {title}"]
        names = [s for s in doc[k] if k != "watchlist" or s not in doc["near"]]
        lines.extend([f"**{s}** · {explanation(doc['securities'][s])}" for s in names] or ["无"])
    lines += [
        "## 偏空观察",
        "仅研究正股下行。观察线 / 失效位（美元）",
        "  \n".join(
            f"{s} · "
            + ", ".join(
                f"{e['key']} {num(e['line'])}/{num(e['stop'])}" for e in doc["risk_detail"][s]["events"]
            )
            for s in doc["bearish"]
        )
        or "无",
        "## 历史验证",
        research_text(doc),
    ]
    for g, title in (("markets", "市场"), ("sectors", "行业"), ("themes", "主题")):
        lines += [
            f"## {title} ETF",
            "ETF | 5日% | 20日% | 60日% | 趋势20/50 | 异动\n---|---:|---:|---:|---|---\n"
            + "\n".join(
                f"{r['symbol']} | {num(r['ret5'])} | {num(r['ret20'])} | {num(r['ret60'])} | {num(r['trend20'])}/{num(r['trend50'])} | {' '.join(r['signals'])}"
                for r in doc["etfs"][g]
            ),
        ]
    lines += [
        "## 全榜与排除",
        "代码 | 主链 | 趋势 | 机会 | 风险 | 状态\n---|---|---:|---:|---:|---\n"
        + "\n".join(
            f"{r['symbol']} | {r['chain']} | {r['trend']} | {r['opportunity']} | {r['risk']} | {reasons(r)}"
            for r in doc["ranking"]
        ),
        f"仅供研究 · {doc['run_id']} · [结构化数据](us_technical_latest.json) · [下载图表后本地打开](us_technical_latest.html)",
    ]
    return "\n\n".join(lines) + "\n"


def html(doc, frames):
    page = (Path(__file__).with_name("page.html")).read_text(encoding="utf8")

    def options(seq):
        return "".join(f"<option>{escape(s)}</option>" for s in sorted(set(seq)))

    rows = doc["ranking"]
    blocks = []
    for r in rows:
        s = r["symbol"]
        info = doc["securities"].get(s)
        desc = (
            explanation(info)
            if info
            else "、".join(NAMES[k.removeprefix("F:")] for k in r["signals"]) or "暂无新信号"
        )
        link = f'<a href="#chart-{s}">{s} ↘</a>' if info and info["chart"] else s
        blocks.append(
            f"""<article data-chain="{r["chain"]}" data-signal="{" ".join(r["signals"])}" data-risk="{r["risk"]}"><b>{link}</b> {r["chain"]} <strong>{r["trend"]:.0f} / {r["opportunity"]:.0f} / {r["risk"]:.0f}</strong><p>{escape(desc)}</p><small>{" · ".join(r["signals"])} {reasons(r)}</small></article>"""
        )
    charts = []
    for s in doc["ai_candidates"]:
        r = doc["securities"][s]
        v = r["values"]
        event = primary(r)
        chart = svg(s, frames[s], doc["as_of_et"], event | {"levels": r["levels"]} if event else None)
        charts.append(
            f'<section id="chart-{s}"><h2>{s} · {r["reason"]}</h2><p>{escape(explanation(r))}</p><div class="chart">{chart}</div><p>已结束周 {v["week_date"]} · 收盘 {num(v["week_close"])} · 周均线 {num(v["week_ma"])}</p></section>'
        )
    groups = []
    for g, name in (("markets", "市场"), ("sectors", "行业"), ("themes", "主题")):
        groups.append(f"<details><summary>{name} ETF · 5 / 20 / 60 日 %</summary>")
        groups.extend(
            f"<p>{r['symbol']} {r['name']}　{num(r['ret5'])} / {num(r['ret20'])} / {num(r['ret60'])}　{' '.join(r['signals'])}</p>"
            for r in doc["etfs"][g]
        )
        groups.append("</details>")
    fields = dict(
        title=doc["as_of_et"],
        run=doc["run_id"],
        overview="".join(f"<p>{escape(x)}</p>" for x in overview(doc)),
        links="".join(f'<a href="#chart-{s}">{s}</a>' for s in doc["ai_candidates"]),
        charts="".join(charts),
        etfs="".join(groups),
        cards="".join(blocks),
        signals=options(k for r in rows for k in r["signals"]),
        chains=options(r["chain"] for r in rows),
        risk=str(RULES["selection"]["risk"]),
        study=escape(research_text(doc)),
    )
    for k, v in fields.items():
        page = page.replace("{{" + k + "}}", v)
    return page


def validate_bundle(files):
    d = json.loads(files["json"])
    SCHEMA.validate(d)
    if d["ai_scan"] != full_scan(d["securities"], d["opportunities"]) or set(d["securities"]) != {
        r["symbol"] for r in d["ranking"]
    }:
        raise ValueError("incomplete AI scan")
    if (d["origin"] == "forward") != ("forward" in d):
        raise ValueError("report origin mismatch")
    for k in ("md", "html"):
        if not all(d[t] in files[k] for t in ("run_id", "as_of_et")):
            raise ValueError("report identity mismatch")
    for s in d["ai_candidates"]:
        item = d["securities"][s]
        section = files["html"].split(f'id="chart-{s}"')[-1].split("</section>")[0]
        for k, title in [("support", "支撑"), ("resistance", "压力"), ("invalid", "失效")]:
            v = item["levels"].get(k)
            if v and f">{title} {v:.2f}</text>" not in section:
                raise ValueError("chart price mismatch")
        if f'id="chart-{s}"' not in files["html"] or not item["chart"]:
            raise ValueError("unlinked chart")
    return d


def render(doc, frames):
    files = dict(json=encode(doc) + "\n", md=markdown(doc), html=html(doc, frames))
    validate_bundle(files)
    return files
