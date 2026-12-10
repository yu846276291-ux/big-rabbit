"""Collect or repair a single trading day and publish the latest dated report."""
import argparse
from contextlib import contextmanager
import json
import logging
import os
import re
import sys
from datetime import datetime, time
from pathlib import Path

os.environ.setdefault("TQDM_DISABLE", "1")

from archive import MODULES, quality, valid_core
from collector import DataError, SHANGHAI, collect, trade_dates
from mailer import configured, render_html, send
from processor import allowed_concept, atomic_write, build_snapshot, coverage_text, history_files, markdown, read_day, report

ROOT = Path(__file__).resolve().parents[1]


def parse_day(value):
    if not re.fullmatch(r"[0-9]{8}", value):
        raise argparse.ArgumentTypeError("日期须为 YYYYMMDD")
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("无效日期") from exc


def clock():
    return datetime.now(SHANGHAI)


def note(message):
    logging.info("%s", message)
    if path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(message + "\n\n")


def output(key, value):
    if path := os.getenv("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


@contextmanager
def archive_lock(root):
    # OS releases the lock if the process exits. All dates share latest_report.md.
    path = root / "output/run.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def status(snapshot, equity=None):
    checks = quality(snapshot)
    note("；".join(MODULES[k] + (" ✓" if ok else " 待补采") for k, ok in checks.items()))
    note(coverage_text(snapshot))
    complete = all(checks.values()) and (not equity or equity.status == "complete")
    note("是否仍需补采：" + ("否" if complete else "是（部分完成）"))
    return checks


def observations(raw, needed):
    sources = {"market": "quotes", "limits": "quotes", "selloff": "quotes", "up": "up",
               "prior": "prior", "industry": "industries", "concept": "concepts"}
    messages = []
    for key, source in sources.items():
        if key not in needed:
            continue
        data = raw[source]
        detail = "接口暂缺，沿用已有有效字段" if data is None else f"收到 {len(data)} 条"
        if key == "industry" and raw["members"] is None:
            detail += "，成分归属暂缺"
        messages.append(MODULES[key] + " " + detail)
    note("本次接口返回：" + "；".join(messages))


def publish_report(history, stamp, latest, calendar, extra=()):
    def blocks(stamp):
        return report(history, len(history), stamp, calendar) + list(extra)
    result = blocks(stamp)
    content = markdown(result)
    if latest.exists():
        prior = latest.read_text(encoding="utf-8")
        old = re.search(r"^生成时间（北京时间）：(.+)$", prior, re.M)
        if old and prior == content.replace("生成时间（北京时间）：" + stamp, old[0], 1):
            return blocks(old[1]), False
    atomic_write(latest, content)
    return result, True


def load_history(folder, calendar):
    dates = {str(d) for d in calendar}
    files = [p for p in history_files(folder) if p.stem in dates]
    history = []
    for path in files:
        try:
            entry = read_day(path)
            if not valid_core(entry["market"]):
                raise ValueError("核心行情无效")
        except (ValueError, UnicodeError):
            if path == files[-1]:
                raise DataError(f"最新归档 {path.stem} 需修复，保留现有报告") from None
            note(f"历史归档 {path.stem} 无法校验，按缺失交易日处理")
            continue
        history.append(entry)
    return history


def process(day, today, calendar, root, dry_run, force, defer_mail, with_equity=False, equity=None):
    folder = root / "data/daily"
    path = folder / f"{day}.json"
    latest = root / "latest_report.md"
    previous = None
    if path.exists():
        try:
            previous = read_day(path)
        except (ValueError, UnicodeError) as exc:
            note(f"{path.name} 无法按目标日解析，将在核心行情通过后重建（{type(exc).__name__}）")
    files = history_files(folder)
    expected = max(str(day), files[-1].stem if files else str(day))
    current = latest.read_text(encoding="utf-8") if latest.exists() else ""
    report_ok = f"数据日期：{expected}" in current.splitlines() and "## 6. 行业趋势与资金关注度" in current.splitlines()
    checks = quality(previous or {})
    needed = set(MODULES) if force else {k for k, ok in checks.items() if not ok}
    mode = ("强制重跑" if force else "补采") if previous else "首次采集"
    if not needed:
        mode = "从归档生成报告"
    note(mode + ("：" + "、".join(MODULES[k] for k in MODULES if k in needed) if needed else ""))
    snapshot = previous
    if needed:
        raw = collect(day, calendar[calendar.index(day)-1], today, allowed_concept, needed, None if force else previous)
        observations(raw, needed)
        snapshot = build_snapshot(day, raw, previous, needed)
    if not quality(snapshot)["market"]:
        raise DataError("核心行情校验失败")
    # Persist a reservation before SMTP. An interrupted delivery requires manual
    # diagnosis, as a remote SMTP server can accept mail before the client exits.
    if path.exists() and (previous is None or previous.get("schema_version") == 1):
        snapshot.setdefault("mail_delivery", "legacy_unknown")
    mail_ready = os.getenv("MAIL_CONFIGURED") == "true" if defer_mail else configured()
    mail_due = not dry_run and bool(needed) and not snapshot.get("mail_delivery")
    reserve = mail_due and mail_ready
    if defer_mail and mail_due:
        output("mail_status", "reserved" if reserve else "configuration_missing")
        if not mail_ready:
            missing = os.getenv("MAIL_MISSING") or "请检查 SMTP_HOST、SMTP_PORT、SMTP_USER、SMTP_PASS、MAIL_TO"
            note(f"邮件状态 configuration_missing，SMTP 配置缺失：{missing}")
    if reserve:
        snapshot["mail_delivery"] = "reserved"
    if needed:
        atomic_write(path, json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    history = load_history(folder, calendar)
    stamp = clock().strftime("%Y-%m-%d %H:%M:%S")
    extra = []
    if with_equity:
        from equity_run import EquityRun
        equity = equity or EquityRun()
        equity.collect(root, day, today, calendar, force, note)
        equity.research(root, day, calendar)
        target_extra = equity.appendix(root, str(day))
        extra = target_extra
        if history[-1]["date"] != str(day):
            newest = datetime.fromisoformat(history[-1]["date"]).date()
            if (root / "data/equity_daily" / f"{newest}.jsonl.gz").exists():
                equity.research(root, newest, calendar)
            extra = equity.appendix(root, str(newest))
    elif (root / "data/equity_quality" / (history[-1]["date"] + ".json")).is_file():
        from equity_report import blocks as equity_blocks
        extra = equity_blocks(root, history[-1]["date"])
    blocks, changed = publish_report(history, stamp, latest, calendar, extra)
    if equity:
        equity.report_generated = changed
    if not (equity and equity.reasons) and not needed and report_ok and not changed and not dry_run:
        note("已完成跳过，归档和报告正文均已核验")
        status(snapshot, equity)
        return "skipped"
    if dry_run or reserve:
        if history[-1]["date"] != str(day):
            earlier = [d for d in history if d["date"] <= str(day)]
            blocks = report(earlier, len(earlier), stamp, calendar)
            if with_equity:
                blocks += target_extra
        html = render_html(blocks)
        if dry_run:
            atomic_write(root / "output/preview.html", html)
        elif defer_mail:
            atomic_write(root / "output/mail.html", html)
            atomic_write(root / "output/mail.txt", markdown(blocks))
            output("mail_date", str(day))
        else:
            try:
                send(snapshot, markdown(blocks), html)
            except Exception as exc:
                note(f"SMTP 投递未确认（{type(exc).__name__}）")
                raise
    elif not mail_ready:
        logging.info("未配置 SMTP 环境变量，跳过邮件发送")
    output("published", "true")
    note(f"报告已生成，数据日期 {history[-1]['date']}")
    complete = all(status(snapshot, equity).values())
    if equity and equity.status in ("partial", "failed"):
        return "equity_" + equity.status
    return "complete" if complete else "partial"


def run(target=None, dry_run=False, root=ROOT, force=False, defer_mail=False, with_equity=False):
    now = clock()
    day = target or now.date()
    equity = None
    if with_equity:
        from equity_run import EquityRun
        equity = EquityRun()
    note(f"触发方式 {os.getenv('GITHUB_EVENT_NAME', 'local')}，目标日期 {day}，采集启动 {now:%Y-%m-%d %H:%M:%S}（北京时间）")
    try:
        calendar = trade_dates()
        if day not in calendar:
            if day.weekday() < 5 and not calendar[0] <= day <= calendar[-1]:
                raise DataError("目标日期超出新浪交易日历范围")
            note(f"{day} 非 A 股交易日，跳过；无需补采")
            return "holiday"
        if day > now.date() or (day == now.date() and now.time() < time(15)):
            note(f"{day} 尚未收盘，跳过")
            return "open"
        if day == calendar[0]:
            raise DataError("缺少上一交易日")
        with archive_lock(root):
            return process(day, now.date(), calendar, root, dry_run, force, defer_mail, with_equity, equity)
    except Exception as exc:
        if equity and equity.status == "skipped":
            equity.reasons.append(f"前置交易日或传统核心采集失败（{type(exc).__name__}）")
        note(f"运行失败，需检查或补采（{type(exc).__name__}）")
        raise
    finally:
        if equity:
            for key, value in equity.outputs(day).items():
                output(key, value)
                note(f"{key} = {value}")
        note(f"采集检查结束 {clock():%Y-%m-%d %H:%M:%S}（北京时间）")


def main():
    parser = argparse.ArgumentParser(description="采集 A 股收盘数据并生成复盘报告")
    parser.add_argument("--date", type=parse_day, help="北京时间交易日期 YYYYMMDD")
    parser.add_argument("--dry-run", action="store_true", help="生成本地报告及 HTML 预览，跳过邮件")
    parser.add_argument("--force", action="store_true", help="重新请求全部模块，保留已有有效数据")
    parser.add_argument("--defer-mail", action="store_true", help="Actions 推送成功后再投递已预留邮件")
    parser.add_argument('--with-equity', action='store_true', help='采集逐股归档并生成研究附录')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        result = run(args.date, args.dry_run, force=args.force, defer_mail=args.defer_mail, with_equity=args.with_equity)
    except Exception as exc:
        logging.error("运行失败：%s", type(exc).__name__)
        return 1
    return {"equity_partial": 20, "equity_failed": 21}.get(result, 0)


if __name__ == "__main__":
    sys.exit(main())
