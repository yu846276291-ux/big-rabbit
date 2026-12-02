"""Turn dated daily bars into compact archives and a shared Markdown/HTML report."""
import math
from collections import defaultdict

from .collector import BENCHMARKS, MACRO, SECTORS, THEMES

MISSING = "今日接口暂缺"


def value(series, day):
    v = series.get(day)
    return float(v) if v is not None and math.isfinite(v) and v > 0 else None


def metrics(bars, sessions):
    day = sessions[-1]
    close = value(bars.Close, day)
    volume = value(bars.Volume, day)
    row = {"close": close, "amount": close * volume / 1e8 if close and volume else None}
    for size in (1, 5, 10):
        base = value(bars.Close, sessions[-1-size]) if len(sessions) > size else None
        row[f"pct{size}"] = (close / base - 1) * 100 if close and base else None
    previous = [value(bars.Volume, d) for d in sessions[-21:-1]]
    row["rvol"] = volume * 20 / sum(previous) if volume and len(previous)==20 and all(previous) else None
    return row


def ordered(rows, field, descending=True):
    return sorted((r for r in rows if r.get(field) is not None),
                  key=lambda r: ((-1 if descending else 1)*r[field], r["symbol"]))


def compact(row):
    return {k: round(v, 2 if k in ("amount", "rvol") else 6) if isinstance(v,float) else v
            for k,v in row.items()}


def snapshot(bars, sessions, stocks, sources):
    required = BENCHMARKS | SECTORS | THEMES
    absent = sorted(required.keys() - bars.keys())
    if absent:
        raise ValueError("核心 ETF 缺少目标日或前收盘：" + ", ".join(absent))
    observations = {t: metrics(frame,sessions) for t,frame in bars.items()}

    def panel(mapping):
        return [compact(dict(symbol=t, name=n, **observations[t])) for t,n in mapping.items()]

    macro = {}
    for t in MACRO:
        row = observations.get(t)
        if row is None:
            macro[t] = None
            continue
        macro[t] = {"close": round(row["close"], 6), "pct1": round(row["pct1"], 6)}
        if t == "^TNX":
            previous = value(bars[t].Close, sessions[-2])
            macro[t]["bp"] = round((row["close"] - previous) * 100, 2)
    eligible = [dict(symbol=t, **stock, **observations[t]) for t, stock in stocks.items() if t in bars]
    if not eligible:
        raise ValueError("成分股行情全部缺失")
    # Make threshold decisions on full precision before formatting. Tiny float
    # noise at exactly 5% must not change admission.
    winners = (r for r in eligible if round(r["pct1"],10) >= 5 and r["amount"] >= 3)
    losers = (r for r in eligible if round(r["pct1"],10) <= -5 and r["amount"] >= 3)
    def picks(rows, key):
        return [compact({k:r[k] for k in ("symbol","name","pct1","amount","rvol","sector")})
                for r in ordered(rows, key)[:10]]
    return {"schema_version":1, "date":str(sessions[-1]), "universe_sources":sources,
            "universe_size":len(stocks), "stock_count":len(eligible), "stock_missing":sorted(stocks.keys()-bars.keys()),
            "benchmarks":panel(BENCHMARKS), "macro":macro,
            "breadth_pp":round(observations["RSP"]["pct1"] - observations["SPY"]["pct1"], 6),
            "sectors":ordered(panel(SECTORS),"pct1"), "themes":ordered(panel(THEMES),"pct1"),
            "winners":picks(winners, "pct1"), "losers":picks(losers, "amount")}


def hits(history, direction):
    dates = defaultdict(list)
    for day in history:
        for row in ordered(day["sectors"], "pct1", direction == "top")[:4]:
            dates[row["name"]].append(day["date"])
    return sorted(((n,len(ds),ds[-1]) for n,ds in dates.items() if len(ds)>=2), key=lambda r:(-r[1],r[0]))


def fmt(x, digits=2):
    return MISSING if x is None else f"{x:.{digits}f}"


def report(history, generated):
    d=history[-1]
    blocks=[("h1","美股每日收盘资金与板块趋势"),("p",f"美股交易日期（美东）：{d['date']}"),
            ("p",f"生成时间（北京时间）：{generated}"),("p",f"历史样本数：已积累 {len(history)} 个交易日")]
    def heading(title):
        blocks.append(("h2",title))
    def table(title, headers, rows):
        blocks.append(("h3",title))
        blocks.append(("table",(headers,rows)) if rows else ("p","无符合条件的记录。"))
    def etfs(title, rows):
        table(title, ["代码","名称","当日涨跌幅 %","5日涨跌幅 %","估算成交额（亿美元）"],
              [[r["symbol"],r["name"],fmt(r["pct1"]),fmt(r["pct5"]),fmt(r["amount"])] for r in rows])

    heading("市场温度计与宏观风向标")
    etfs("指数与风格 ETF",d["benchmarks"])
    blocks.append(("p",f"市场宽度差值（RSP − SPY）：{fmt(d['breadth_pp'])} 个百分点。正值表示等权组合跑赢市值加权组合。"))
    rows=[]
    for t,name in MACRO.items():
        point = d["macro"][t] or {}
        is_rate = t == "^TNX"
        rows.append([t,name,fmt(point.get("close"),3 if is_rate else 2),"%" if is_rate else "点",
                     fmt(point.get("bp" if is_rate else "pct1")), "bp" if is_rate else "%"])
    table("宏观收盘",["代码","指标","收盘","单位","日变化","变化单位"],rows)
    heading("标普行业 ETF 排行")
    etfs("领涨 Top 4", ordered(d["sectors"],"pct1")[:4])
    etfs("领跌 Top 4", ordered(d["sectors"],"pct1",False)[:4])
    heading("主题与跨市场观察")
    etfs("10 只主题 ETF",d["themes"])
    heading("成分股异动")
    src = d["universe_sources"]
    blocks.append(("p",f"报价覆盖 {d['stock_count']}/{d['universe_size']}。成分表取自标普500（{src['sp500']}）、纳指100（{src['ndx100']}），历史补跑使用采集时可查成分。"))
    if d["stock_missing"]:
        blocks.append(("p","行情暂缺："+"、".join(d["stock_missing"])))
    for key, title in (("winners","强势主攻大票"),("losers","放量大跌警示股")):
        table(title,["代码","名称","涨跌幅 %","估算成交额（亿美元）","20日量比","GICS 行业"],
              [[r["symbol"],r["name"],fmt(r["pct1"]),fmt(r["amount"]),fmt(r["rvol"]),r["sector"] or MISSING]
               for r in d[key]])
    heading("近 5 日 / 10 日趋势")
    for size in (5,10):
        window=history[-size:]
        blocks.append(("h3",f"近 {size} 个已归档交易日（{window[0]['date']} 至 {d['date']}）"))
        if len(window)<size:
            blocks.append(("p",f"历史样本积累中（当前第 {len(window)}/{size} 个交易日）"))
        for direction,title in (("top","持续吸金主线"),("bottom","持续退潮方向")):
            table(f"{size} 日{title}",["行业","上榜次数","最近上榜日期"],hits(window,direction))
        for key, title in (("sectors","行业"),("themes","主题")):
            field=f"pct{size}"
            top = ordered(d[key],field)[:3]
            bottom = ordered(d[key],field,False)[:3]
            rows=[[side,i,r["symbol"],r["name"],fmt(r[field])] for side,group in (("前三",top),("后三",bottom))
                  for i,r in enumerate(group,1)]
            table(f"{title} ETF 近 {size} 个交易日累计涨跌幅",["方向","序位","代码","名称","累计 %"],rows)
    rows=[]
    for day in history[-5:]:
        prices={r["symbol"]:r["close"] for r in day["benchmarks"]}
        macro=day["macro"]
        rows.append([day["date"],fmt(prices["SPY"]),fmt(prices["QQQ"]),fmt((macro["^VIX"] or {}).get("close")),
                     fmt((macro["^TNX"] or {}).get("close"),3)])
    table("近 5 个归档日宏观与情绪序列",["美东日期","SPY 收盘（美元）","QQQ 收盘（美元）","VIX（点）","10Y 收益率 %"],rows)
    blocks.append(("p","ETF 累计收益取交易日窗口两个端点的 Yahoo Close，未计分红再投资。成交额以收盘价乘成交量估算；吸金与退潮按行业排名频次统计。量比使用不含当日的前 20 个 NYSE 交易日。"))
    return blocks


def markdown(blocks):
    def line(row):
        return "| " + " | ".join(str(x).replace("|",r"\|").replace("\n"," ") for x in row) + " |"
    parts=[]
    for kind, body in blocks:
        if kind=="table":
            headers, rows=body
            parts.append("\n".join([line(headers),line(["---"]*len(headers)),*map(line,rows)]))
        else:
            parts.append(("#"*int(kind[1])+" " if kind.startswith("h") else "")+body)
    return "\n\n".join(parts)+"\n"
