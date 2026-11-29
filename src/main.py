"""Run with python src/main.py [--date YYYYMMDD] [--dry-run]."""
import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, time
from pathlib import Path

os.environ.setdefault("TQDM_DISABLE", "1")

from collector import DataError, SHANGHAI, collect, trade_dates
from mailer import render_html, send
from processor import (
    allowed_concept, atomic_write, build_snapshot, history_files, markdown, preserve_available, read_day, report,
)

ROOT = Path(__file__).resolve().parents[1]


def parse_day(value):
    if not re.fullmatch(r"[0-9]{8}", value):
        raise argparse.ArgumentTypeError("日期须为 YYYYMMDD")
    try:
        return datetime.strptime(value, "%Y%m%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("无效日期") from exc


def run(target, dry_run, root=ROOT):
    now = datetime.now(SHANGHAI)
    day = target or now.date()
    calendar = trade_dates()
    if day not in calendar:
        if day.weekday() < 5 and not calendar[0] <= day <= calendar[-1]:
            raise DataError("目标日期超出新浪交易日历范围")
        logging.info("%s 非 A 股交易日，跳过", day)
        return
    if day > now.date() or (day == now.date() and now.time() < time(15)):
        logging.info("%s 尚未收盘，跳过", day)
        return
    idx = calendar.index(day)
    if idx == 0:
        raise DataError("交易日历没有前一交易日")
    raw = collect(day, calendar[idx - 1], now.date(), allowed_concept)
    snapshot = build_snapshot(day, raw)
    folder = root / "data" / "daily"
    path = folder / f"{day.isoformat()}.json"
    preserve_available(snapshot, read_day(path) if path.exists() else None)
    atomic_write(path, json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    files = history_files(folder)
    generated = datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")

    def build(paths, stamp):
        return report([read_day(p) for p in paths[-10:]], len(paths), stamp)

    latest = root / "latest_report.md"
    latest_blocks = build(files, generated)
    content = markdown(latest_blocks)
    # Preserve the generation time if the entire published report is identical.
    if latest.exists():
        prior = latest.read_text(encoding="utf-8")
        stamp = re.search(r"^生成时间（北京时间）：(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)$", prior, re.M)
        if stamp and prior == content.replace("生成时间（北京时间）：" + generated, stamp[0], 1):
            latest_blocks = build(files, stamp[1])
            content = prior
    atomic_write(latest, content)
    target_blocks = latest_blocks if files[-1] == path else build([p for p in files if p.stem <= path.stem], generated)
    if dry_run:
        atomic_write(root / "output" / "preview.html", render_html(target_blocks))
        logging.info("dry-run 已生成 HTML 预览，跳过邮件发送")
    else:
        # Persist the complete report in Actions even if SMTP subsequently fails.
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write("published=true\n")
        send(snapshot, markdown(target_blocks), render_html(target_blocks))
    logging.info("%s 已归档，根目录报告日期为 %s", day, files[-1].stem)


def main():
    parser = argparse.ArgumentParser(description="采集 A 股收盘数据并生成复盘报告")
    parser.add_argument("--date", type=parse_day, help="北京时间交易日期 YYYYMMDD")
    parser.add_argument("--dry-run", action="store_true", help="生成本地报告及 HTML 预览，跳过邮件")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        run(args.date, args.dry_run)
    except Exception as exc:
        logging.error("运行失败：%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
