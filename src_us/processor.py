"""Turn dated daily bars into compact archives and a shared Markdown/HTML report."""
from collections import defaultdict

from .chain_report import sections
from .collector import MACRO, THEMES

MISSING = "今日接口暂缺"


def metrics(bars, sessions):
    from .analytics import Tape
    return Tape({"quote":bars},sessions).row("quote",len(sessions)-1)


def ordered(rows, field, descending=True):
    return sorted((r for r in rows if r.get(field) is not None),
                  key=lambda r: ((-1 if descending else 1)*r[field], r["symbol"]))


def snapshot(bars, sessions, stocks, sources):
    # Programmatic snapshots use the explicitly supplied universe and original ten themes.
    from .analytics import Tape, build_paths
    from .snapshot import build
    from .settings import settings
    cfg=settings()
    tape=Tape(bars,sessions)
    return build(tape,build_paths(tape,cfg),len(sessions)-1,
                 {s:dict(r,chains=r.get("chains",[])) for s,r in stocks.items()},sources,THEMES,cfg)


def hits(history, direction):
    dates = defaultdict(list)
    for day in history:
        for row in ordered(day["sectors"], "pct1", direction == "top")[:4]:
            dates[row["name"]].append(day["date"])
    return sorted(((n,len(ds),ds[-1]) for n,ds in dates.items() if len(ds)>=2), key=lambda r:(-r[1],r[0]))


def fmt(x, digits=2):
    return MISSING if x is None else f"{x:.{digits}f}"


def report(history, generated, total=None):
    d=history[-1]
    blocks=[("h1","美股每日收盘资金与板块趋势"),("p",f"美股交易日期（美东）：{d['date']}"),
            ("p",f"生成时间（北京时间）：{generated}"),("p",f"历史样本数：已积累 {total or len(history)} 个交易日")]
    if d.get("schema_version")==2:
        c=d["coverage"]
        blocks.append(("p",f"报价覆盖 {c['stocks']}/{c['expected']}（{fmt(c['pct'])}%），产业链当日完整 {c['chains_complete']}/{c['chains_expected']}。具体缺项见末表。"))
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
    etfs(f"全部 {len(d['sectors'])} 大行业",ordered(d["sectors"],"pct1"))
    heading("主题与跨市场观察")
    etfs(f"{len(d['themes'])} 只主题 ETF",d["themes"])
    heading("成分股异动")
    src = d["universe_sources"]
    blocks.append(("p",f"报价覆盖 {d['stock_count']}/{d['universe_size']}。指数成分表取自标普500（{src['sp500']}）、纳指100（{src['ndx100']}），历史补跑使用采集时可查成分。"))
    if d["stock_missing"]:
        blocks.append(("p","行情暂缺："+"、".join(d["stock_missing"])))
    for key, title in (("winners","强势主攻大票"),("losers","高成交额大跌股（兼容榜）")):
        table(title,["代码","名称","涨跌幅 %","估算成交额（亿美元）","20日量比","GICS 行业"],
              [[r["symbol"],r["name"],fmt(r["pct1"]),fmt(r["amount"]),fmt(r["rvol"]),r["sector"] or MISSING]
               for r in d[key]])
    heading("近 5 日 / 10 日趋势")
    for size in (5,10):
        window=history[-size:]
        blocks.append(("h3",f"近 {size} 个已归档交易日（{window[0]['date']} 至 {d['date']}）"))
        if len(window)<size:
            blocks.append(("p",f"历史样本积累中（当前第 {len(window)}/{size} 个交易日）"))
        for direction,title in (("top","持续领涨行业 ETF"),("bottom","持续落后行业 ETF")):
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
    blocks.append(("p","ETF 累计收益取交易日窗口两个端点的 Yahoo Close，未计分红再投资。成交额以收盘价乘成交量估算。持续领涨和持续落后按标普行业 ETF 日涨跌幅进入前四或后四的频次统计，不代表 ETF 真实资金净流入。量比使用不含当日的前 20 个 NYSE 交易日。"))
    if d.get("schema_version")==2:
        blocks.extend(sections(history,fmt))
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
