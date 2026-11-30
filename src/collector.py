"""Public market data adapters. Dates passed to upstreams are Shanghai trade dates."""
from collections import Counter
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
import io
import json
import logging
import math
import random
import re
import struct
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import akshare as ak
import pandas as pd
import requests
from akshare.index.index_research_sw import _sw_session
from archive import SW_CODES, valid_concept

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


def verified_sw():
    # Upstream 1.20.70 disables TLS checks on its cached SW-only session.
    _sw_session().verify = str(Path(__file__).resolve().parents[1] / "config/swsresearch-ca.pem")


@lru_cache(maxsize=1)
def classification_history():
    verified_sw()
    return ak.stock_industry_clf_hist_sw()


def membership(day):
    data = classification_history()
    data = data.loc[data.start_date <= day].sort_values(["start_date", "update_time"])
    data = data.drop_duplicates("symbol", keep="last")
    return data.set_index("symbol").industry_code.str[:2].map(SW_NAMES)


def industries(day, previous, today):
    verified_sw()
    def daily(target):
        df = ak.index_analysis_daily_sw(symbol="一级行业", start_date=ymd(target), end_date=ymd(target))
        df = df.loc[df["发布日期"] == target].set_index("指数名称", verify_integrity=True)
        if df["指数代码"].astype(str).to_dict() != SW_CODES or df["涨跌幅"].isna().any():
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


@lru_cache(maxsize=768)
def concept_prices(name, first_year, last_year):
    # AKShare downloads yearly bars. Keeping a bounded in-process cache also
    # lets a multi-day backfill read the same verified series only once.
    df = ak.stock_board_concept_index_ths(symbol=name, start_date=f"{first_year}0101", end_date=f"{last_year}1231")
    return df.set_index("日期", verify_integrity=True)["收盘价"].dropna().to_dict()


def concept_payload(symbol, period, headers):
    response = requests.get(f"https://d.10jqka.com.cn/v4/line/{symbol}/01/{period}.js", headers=headers, timeout=15)
    response.raise_for_status()
    prefix = f"quotebridge_v4_line_{symbol}_01_{period}("
    payload = response.text.strip().rstrip(";")
    if not payload.startswith(prefix) or not payload.endswith(")"):
        raise DataError("行情代码或报文格式不符")
    return json.loads(payload[len(prefix):-1])


def confirmed_concept_close(quote, day, today, recent, annual):
    stamp = str(quote["1"])
    if not re.fullmatch(r"[0-9]{8}", stamp) or not ymd(day) <= stamp <= ymd(today):
        raise DataError("收盘快照日期不符")
    if stamp > ymd(day):
        if recent is None or (annual is not None and abs(annual - recent) > .0011):
            raise DataError("历史收盘点位不符")
        return recent
    dt = str(quote.get("dt", ""))
    after_close = re.fullmatch(r"(?:[01]\d|2[0-3])[0-5]\d", dt) and (
        dt >= "1500" or (today > day and dt < "0930"))
    if quote.get("open") != 0 or not after_close:
        raise DataError("收盘快照时间或闭市状态未确认")
    close = float(quote["11"])
    if not any(v is not None and abs(v - close) <= .0011 for v in (recent, annual)):
        raise DataError("闭市快照与日线点位不符")
    return close


def recent_concept_prices(code, day, previous, annual, today=None):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/89.0.4389.90 Safari/537.36",
               "Referer": "https://q.10jqka.com.cn/"}
    page = requests.get(f"https://q.10jqka.com.cn/gn/detail/code/{code}", headers=headers, timeout=15)
    page.raise_for_status()
    match = re.search(r"""<input\b[^>]*\bid=["']clid["'][^>]*\bvalue=["'](\d+)["']""", page.text)
    if not match:
        raise DataError("缺少同花顺行情代码")
    symbol = "bk_" + match[1]
    bars = concept_payload(symbol, "last", headers)["data"]
    wanted = {ymd(day): day, ymd(previous): previous}
    prices = {}
    for bar in bars.split(";"):
        fields = bar.split(",")
        if fields[0] in wanted:
            d = wanted[fields[0]]
            close = float(fields[4])
            if d in prices or (d in annual and (d == previous or today is None) and abs(close - annual[d]) > .0011):
                raise DataError("同指数重复日线或与年线文件收盘值不符")
            prices[d] = close
    if today is not None:
        quote = concept_payload(symbol, "today", headers)[symbol]
        prices[day] = confirmed_concept_close(quote, day, today, prices.get(day), annual.get(day))
    return prices


def concept_changes(day, previous, allowed, existing=(), today=None):
    today = today or datetime.now(SHANGHAI).date()
    check_close = 0 <= (today - day).days <= 7
    directory = retry("同花顺概念目录", ak.stock_board_concept_name_ths)
    directory = directory.loc[directory["name"].map(allowed), ["code", "name"]].drop_duplicates()
    if directory.empty or directory.code.duplicated().any() or directory.name.duplicated().any():
        raise DataError("同花顺概念目录为空或存在重复标识")
    available = {r["code"]: r for r in existing if valid_concept(r)}
    rows = []
    todo = []
    for code, name in directory.itertuples(index=False):
        code = str(code)
        old = available.get(code)
        if old:
            rows.append(dict(old, name=name))
        else:
            todo.append((code, name))

    # Pace starts across both workers. Retry transient errors in later passes
    # so a single failing sector cannot starve the rest of the directory.
    lock = Lock()
    next_start = 0.0
    deadline = time.monotonic() + 18 * 60
    # If a prior run exhausted its budget, visit those outstanding codes first.
    deferred = {r["code"] for r in existing if r.get("status") == "本轮时间预算已用完"}
    todo.sort(key=lambda pair: pair[0] not in deferred)

    def fetch(pair):
        nonlocal next_start
        code, name = pair
        row = dict(code=code, name=name, pct=None, source="同花顺概念指数日线", status="日期不足")
        if check_close:
            row["close_check"] = "pending"
        if time.monotonic() >= deadline:
            return dict(row, status="本轮时间预算已用完")
        with lock:
            time.sleep(max(0, next_start - time.monotonic()))
            next_start = time.monotonic() + random.uniform(.20, .35)
        try:
            try:
                prices = concept_prices(name, previous.year, day.year)
            except (KeyError, ValueError, TypeError):
                prices = {}
            if check_close:
                prices = recent_concept_prices(code, day, previous, prices, today)
                row["source"] = "同花顺同指数近期日线及日期快照核验"
            elif day not in prices or previous not in prices:
                prices = recent_concept_prices(code, day, previous, prices)
                row["source"] = "同花顺同指数近期日线"
            if day in prices and previous in prices and all(math.isfinite(prices[d]) and prices[d] > 0 for d in (day, previous)):
                row.update(pct=round(100 * (prices[day] / prices[previous] - 1), 4), status="ok",
                           close=prices[day], previous_close=prices[previous])
                if check_close:
                    row["close_check"] = "verified"
        except Exception as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            row["status"] = f"HTTP {status}" if status else (str(exc) if isinstance(exc, DataError) else type(exc).__name__)
            if status in (403, 429):
                with lock:
                    next_start = max(next_start, time.monotonic() + 5)
        return row

    with ThreadPoolExecutor(max_workers=2) as workers:
        for attempt in range(4):
            if not todo:
                break
            if attempt:
                time.sleep(random.uniform(3, 5) * 2 ** (attempt - 1))
            pending = []
            for row in workers.map(fetch, todo):
                if attempt < 3 and row["status"] not in ("ok", "日期不足", "本轮时间预算已用完"):
                    pending.append((row["code"], row["name"]))
                else:
                    rows.append(row)
            todo = pending
    LOG.info("概念日线 %s，共 %d 项，沿用 %d 项，状态 %s", day, len(rows), len(available),
             dict(Counter(r["status"] for r in rows)))
    return rows


def collect(day, previous, today, allowed, needed, old=None):
    old = old or {}
    raw = dict(quotes=None, source=None, up=None, prior=None, members=None, industries=None, concepts=None)
    if needed & {"market", "limits", "selloff", "industry"}:
        if "market" in needed:
            raw["quotes"], raw["source"] = market_quotes(day, today)
        else:
            result = optional("补采行情", market_quotes, day, today)
            if result is not None:
                raw["quotes"], raw["source"] = result
    if "up" in needed:
        raw["up"] = pool(ak.stock_zt_pool_em, day, ["代码", "名称", "连板数", "成交额", "封板资金", "所属行业"])
    if "prior" in needed:
        raw["prior"] = pool(ak.stock_zt_pool_previous_em, day, ["代码", "名称", "涨跌幅"])
    if needed & {"selloff", "industry"} and raw["quotes"] is not None:
        raw["members"] = optional("申万行业归属", retry, "申万行业归属", membership, day)
    if "industry" in needed:
        raw["industries"] = optional("行业板块", industries, day, previous, today)
    if "concept" in needed:
        raw["concepts"] = optional("概念板块", concept_changes, day, previous, allowed, old.get("concept_rows") or [], today)
    return raw
