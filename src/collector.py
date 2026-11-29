"""Public market data adapters. Dates passed to upstreams are Shanghai trade dates."""
import io
import logging
import math
import random
import struct
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd
import requests

SHANGHAI = ZoneInfo("Asia/Shanghai")
LOG = logging.getLogger(__name__)


class DataError(RuntimeError):
    pass


def retry(label, fn, *args, **kwargs):
    """Initial call plus at most three retries."""
    for attempt in range(4):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if attempt == 3:
                raise DataError(f"{label}：{exc}") from exc
            LOG.warning("%s，第 %d 次失败（%s），稍后重试", label, attempt + 1, type(exc).__name__)
            time.sleep(random.uniform(3, 5))


def optional(label, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:
        LOG.warning("%s 今日接口暂缺：%s", label, exc)
        return None


def trade_dates():
    # AKShare 1.20 renamed the original Sina calendar.
    name = getattr(ak, "tool_trade_date_hist_sina", None) or ak.calendar_trade_date_hist_sina

    def fetch():
        dates = sorted(set(pd.to_datetime(name()["trade_date"], errors="raise").dt.date))
        if not dates:
            raise DataError("新浪交易日历为空")
        return dates

    return retry("新浪交易日历", fetch)


def ymd(day):
    return day.strftime("%Y%m%d")


def archive_quotes(day):
    """One dated TDX file holds both exchanges and the names used that day."""
    stamp = ymd(day)
    url = f"https://www.tdx.com.cn/products/data/data/g4day/{stamp}.zip"
    response = requests.get(url, timeout=(10, 55))
    response.raise_for_status()
    rows = []
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        for exchange, prefixes in (("sh", ("60", "688", "689")), ("sz", ("000", "001", "002", "003", "300", "301", "302"))):
            base = exchange + stamp[2:]
            codes = archive.read(base + ".cod")
            quotes = archive.read(base + ".md1")
            if len(codes) % 150 or len(quotes) != len(codes) // 150 * 512:
                raise DataError(f"{base} 文件不完整")
            for pos in range(0, len(codes), 150):
                rec = codes[pos:pos + 150]
                code = rec[:6].decode("ascii")
                if not code.startswith(prefixes):
                    continue
                offset = 512 * struct.unpack_from("<H", rec, 32)[0]
                prev = struct.unpack_from("<d", quotes, offset + 4)[0]
                close = struct.unpack_from("<d", quotes, offset + 36)[0]
                amount = struct.unpack_from("<d", quotes, offset + 72)[0]
                if amount == 0:  # suspended or inactive
                    continue
                if not all(math.isfinite(v) and v > 0 for v in (amount, prev, close)):
                    raise DataError(f"{code} 价格或成交额无效")
                name = rec[40:72].split(b"\0", 1)[0].decode("gbk").strip()
                upper, lower = struct.unpack_from("<2d", quotes, offset + 354)
                rows.append((code, name, round((close / prev - 1) * 100, 2), amount, close, upper, lower))
    return validate_quotes(pd.DataFrame(rows, columns=["代码", "名称", "涨跌幅", "成交额", "收盘价", "涨停价", "跌停价"]))


def validate_quotes(frame):
    counts = frame["代码"].str[0].value_counts()
    if (frame["代码"].duplicated().any() or counts.get("6", 0) < 1000
            or counts.get("0", 0) + counts.get("3", 0) < 1000):
        raise DataError("沪深全市场行情缺页或有重复代码")
    if (frame[["成交额", "涨跌幅"]].isin([float("inf"), -float("inf")]).any().any()
            or frame[["成交额", "涨跌幅"]].isna().any().any()
            or (frame["成交额"] < 0).any() or frame["成交额"].sum() <= 0):
        raise DataError("沪深全市场数值不完整")
    return frame


def live_quotes(day):
    frame = ak.stock_zh_a_spot_tx()
    frame = frame.loc[frame.code.str.fullmatch(r"(?:sh6|sz[03])\d{5}")].copy()
    frame["成交额"] = pd.to_numeric(frame.turnover, errors="coerce") * 10_000  # Tencent 万元
    frame["涨跌幅"] = pd.to_numeric(frame.zdf, errors="coerce")
    frame["代码"] = frame.code.str[2:]
    # The ranking has no date. Check same-provider timestamped quotes on BOTH exchanges.
    response = requests.get("https://qt.gtimg.cn/q=sh600519,sz000001", timeout=15)
    response.raise_for_status()
    seen = set()
    for line in response.content.decode("gbk").strip().splitlines():
        fields = line.split("~")
        code, stamp = fields[2], fields[30]
        row = frame.loc[frame["代码"] == code].iloc[0]
        if (stamp[:8] != ymd(day) or stamp[8:12] < "1500"
                or abs(float(fields[3]) - float(row.zxj)) > 0.005
                or abs(float(fields[32]) - row["涨跌幅"]) > 0.011
                or abs(float(fields[37]) * 10_000 - row["成交额"]) > max(row["成交额"] * 0.001, 20000)):
            raise DataError("腾讯行情与目标收盘快照不符")
        seen.add(code)
    if seen != {"600519", "000001"}:
        raise DataError("缺少收盘时间校验样本")
    active = frame.loc[~(frame["成交额"].fillna(0).eq(0) & frame["涨跌幅"].fillna(0).eq(0))]
    return validate_quotes(active.rename(columns={"name": "名称", "zxj": "收盘价"})[
        ["代码", "名称", "成交额", "涨跌幅", "收盘价"]])


def live_details(frame, day):
    # Read exchange price limits and yuan-precision turnover in the same bulk quote.
    def batch(codes):
        symbols = [("sh" if c.startswith("6") else "sz") + c for c in codes]
        response = requests.get("https://qt.gtimg.cn/q=" + ",".join(symbols), timeout=15)
        response.raise_for_status()
        rows = []
        for line in response.content.decode("gbk").strip().splitlines():
            fields = line.split("~")
            if fields[30][:8] != ymd(day):
                raise DataError("限价行情日期不符")
            amount = float(fields[35].rsplit("/", 1)[1])
            rows.append((fields[2], float(fields[3]), amount, float(fields[47] or 0), float(fields[48] or 0)))
        if sorted(codes) != sorted(r[0] for r in rows):
            raise DataError("限价行情未返回全部代码")
        return rows

    rows = []
    codes = frame["代码"].tolist()
    for i in range(0, len(codes), 80):
        rows.extend(retry("腾讯批量涨跌停价", batch, codes[i:i + 80]))
    bounds = pd.DataFrame(rows, columns=["代码", "核对价", "成交额_元", "涨停价", "跌停价"])
    joined = frame.merge(bounds, on="代码", validate="one_to_one")
    if not ((joined["收盘价"].astype(float) - joined["核对价"]).abs() < 0.005).all():
        raise DataError("限价行情与收盘快照的价格不一致")
    joined["成交额"] = joined.pop("成交额_元")
    return validate_quotes(joined.drop(columns="核对价"))


def market_quotes(day, today):
    if day == today:
        data = optional("腾讯收盘行情", retry, "腾讯收盘行情", live_quotes, day)
        if data is not None:
            details = optional("腾讯收盘明细", live_details, data, day)
            if details is not None:
                return details, "腾讯沪深 A 股收盘快照"
    return retry("通达信盘后包", archive_quotes, day), "通达信分日盘后包"


POOL_ENDPOINTS = {
    "stock_zt_pool_em": ("getTopicZTPool", "fbt:asc"),
    "stock_zt_pool_previous_em": ("getYesterdayZTPool", "zs:desc"),
}


def confirmed_empty_pool(name, day):
    # AKShare discards the envelope for empty lists. The provider also returns empty
    # lists for unavailable historical dates, with the latest date in qdate.
    endpoint, sort = POOL_ENDPOINTS[name]
    response = requests.get(
        f"https://push2ex.eastmoney.com/{endpoint}",
        params={"date": ymd(day), "sort": sort, "Pageindex": 0, "pagesize": 10000,
                "dpt": "wz.ztzt", "ut": "7eea3edcaed734bea9cbfc24409ed989"},
        timeout=15,
    )
    response.raise_for_status()
    result = response.json()
    data = result.get("data") or {}
    return (result.get("rc") == 0 and str(data.get("qdate")) == ymd(day)
            and data.get("tc") == 0 and data.get("pool") == [])


def pool(fn, day, fields):
    def fetch():
        frame = fn(date=ymd(day))
        if not len(frame.columns):
            if confirmed_empty_pool(fn.__name__, day):
                return pd.DataFrame(columns=fields)
            raise DataError("上游返回无列空表，无法确认是否为零")
        return frame.loc[:, fields].copy()
    return optional(fn.__name__, retry, fn.__name__, fetch)


# SW2021 classification prefix -> published level-one index name.
SW_NAMES = dict(item.split("=") for item in (
    "11=农林牧渔 22=基础化工 23=钢铁 24=有色金属 27=电子 28=汽车 33=家用电器 34=食品饮料 "
    "35=纺织服饰 36=轻工制造 37=医药生物 41=公用事业 42=交通运输 43=房地产 45=商贸零售 "
    "46=社会服务 48=银行 49=非银金融 51=综合 61=建筑材料 62=建筑装饰 63=电力设备 "
    "64=机械设备 65=国防军工 71=计算机 72=传媒 73=通信 74=煤炭 75=石油石化 76=环保 77=美容护理"
).split())


def membership(day):
    data = ak.stock_industry_clf_hist_sw()
    data = data.loc[data.start_date <= day].sort_values(["start_date", "update_time"])
    data = data.drop_duplicates("symbol", keep="last")
    return data.set_index("symbol").industry_code.str[:2].map(SW_NAMES)


def industries(day, previous, today):
    def daily(target):
        df = ak.index_analysis_daily_sw(symbol="一级行业", start_date=ymd(target), end_date=ymd(target))
        df = df.loc[df["发布日期"] == target].set_index("指数名称", verify_integrity=True)
        if set(df.index) != set(SW_NAMES.values()):
            raise DataError("申万当日一级行业数据未齐")
        return df
    try:
        return retry("申万行业日报", daily, day)["涨跌幅"]
    except DataError:
        if day != today:
            raise
    # On the collection day SW may publish its historical table later than 15:25.
    last = retry("申万上一交易日收盘", daily, previous)["收盘指数"]
    def spot():
        frame = ak.index_spot_sw(symbol="一级行业").set_index("指数名称", verify_integrity=True)
        frame = frame.loc[last.index]
        if not ((frame["昨收盘"] - last).abs() < 0.011).all():
            raise DataError("申万现货与上一交易日收盘不符")
        return 100 * (frame["最新价"] / frame["昨收盘"] - 1)
    return retry("申万收盘快照", spot)


def concept_snapshot(names, quotes):
    df = ak.stock_fund_flow_concept_ths(symbol="即时")
    df = df.loc[df["行业"].isin(names)].copy()
    # Undated table. Match quoted movers against the verified target-day cross section.
    leaders = df[["领涨股", "领涨股-涨跌幅"]].drop_duplicates("领涨股")
    matched = leaders.merge(quotes, left_on="领涨股", right_on="名称")
    matched = matched.loc[matched["涨跌幅"].abs() > 0.1]
    agree = (matched["领涨股-涨跌幅"] - matched["涨跌幅"]).abs() <= 0.02
    if len(matched) < 5 or agree.mean() < 0.95:
        raise DataError("同花顺即时榜与目标收盘行情不符")
    return df.set_index("行业", verify_integrity=True)["行业-涨跌幅"].dropna().to_dict()


def concept_changes(day, previous, today, allowed, quotes):
    directory = retry("同花顺概念目录", ak.stock_board_concept_name_ths)
    names = sorted(set(filter(allowed, directory["name"])))
    if not names:
        raise DataError("同花顺概念目录为空")

    def fetch(name):
        df = ak.stock_board_concept_index_ths(symbol=name, start_date=ymd(previous), end_date=ymd(day))
        prices = df.set_index("日期", verify_integrity=True)["收盘价"]
        if day not in prices or previous not in prices:
            return None
        if not (prices[day] > 0 and prices[previous] > 0):
            raise DataError("指数收盘点位无效")
        return 100 * (prices[day] / prices[previous] - 1)

    def one(name):
        return optional(name, retry, name, fetch, name)

    values_by_name = {}
    source = "同花顺概念目录及相邻交易日收盘价"
    if day == today:
        values_by_name = optional("概念收盘快照", retry, "概念收盘快照", concept_snapshot, names, quotes) or {}
        if values_by_name:
            source = "同花顺概念目录及经收盘行情核对的即时榜，缺项按日线补充"
    pending = [name for name in names if name not in values_by_name]
    with ThreadPoolExecutor(max_workers=3) as workers:
        for start in range(0, len(pending), 12):
            group = pending[start:start + 12]
            batch = list(workers.map(one, group))
            values_by_name.update(zip(group, batch))
            if len(group) == 12 and all(v is None for v in batch):
                LOG.warning("本批 12 个概念均无当日报价，其余缺项统一标记")
                break
    values = [values_by_name.get(name) for name in names]
    missing = [n for n, v in zip(names, values) if v is None]
    frame = pd.DataFrame({"名称": names, "涨跌幅": values}).dropna()
    if frame.empty:
        raise DataError("指定日没有可核验的概念日线")
    return frame, source, missing


def collect(day, previous, today, allowed):
    quotes, source = market_quotes(day, today)
    return {
        "quotes": quotes, "source": source,
        "up": pool(ak.stock_zt_pool_em, day, ["代码", "名称", "连板数", "成交额", "封板资金", "所属行业"]),
        "prior": pool(ak.stock_zt_pool_previous_em, day, ["代码", "名称", "涨跌幅"]),
        "members": optional("申万行业归属", retry, "申万行业归属", membership, day),
        "industries": optional("行业板块", industries, day, previous, today),
        "concepts": optional("概念板块", concept_changes, day, previous, today, allowed, quotes),
    }
