"""Run as python src_us/main.py or python -m src_us.main."""
import argparse
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if __package__ in (None,""):
    sys.path.insert(0,str(ROOT))

from src_us import collector, mailer, processor
from src_us.analytics import Tape, build_paths
from src_us.archive import load, old_scoring, preserve, recalculate, recalculated_path, report_day, serialize, write
from src_us.settings import archived_plan, collection_plan, settings
from src_us.snapshot import build


def parse_date(s):
    if not re.fullmatch(r"[0-9]{8}",s):
        raise argparse.ArgumentTypeError("日期应为 YYYYMMDD")
    try:
        return datetime.strptime(s,"%Y%m%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期无效") from exc


def render_report(paths, generated, destination=None):
    history = [load(p) for p in paths[-10:-1]] + [report_day(paths[-1])]
    blocks = processor.report(history, generated, total=len(paths))
    content = processor.markdown(blocks)
    if destination is None:
        return blocks
    if destination.exists():
        old = destination.read_text(encoding="utf-8")
        old_day = re.search(r"^美股交易日期（美东）：(\d{4}-\d{2}-\d{2})$", old, re.M)
        if old_day and old_day[1] > history[-1]["date"]:
            raise ValueError("已发布的报告日期更新，请恢复对应归档")
        stamp = re.search(r"^生成时间（北京时间）：(.+)$", old, re.M)
        if stamp and content.replace("生成时间（北京时间）：" + generated, stamp[0], 1) == old:
            content = old
            blocks = processor.report(history, stamp[1], total=len(paths))
    write(destination, content)
    return blocks


def publish_report(root, day=None):
    paths = sorted((root / "data/us_daily").glob("????-??-??.json"))
    newest = paths[-1]
    latest_archive = load(newest)
    latest = root / "us_latest_report.md"
    generated = datetime.now(collector.BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    historical = None
    if day and str(day) < newest.stem:
        selected = [p for p in paths if p.stem <= str(day)]
        dated = (
            recalculated_path(selected[-1]).with_suffix(".md") if old_scoring(load(selected[-1])) else None
        )
        historical = render_report(selected, generated, dated)
    # V1 published its own report. Preserve it while replaying earlier V2 archives.
    if latest_archive["schema_version"] == 1 and latest.exists():
        published = latest.read_text(encoding="utf-8").splitlines()
        if f"美股交易日期（美东）：{newest.stem}" in published:
            return historical or render_report(paths, generated), newest.stem
    blocks = render_report(paths, generated, latest)
    if old_scoring(latest_archive):
        write(recalculated_path(newest).with_suffix(".md"), processor.markdown(blocks))
    return historical or blocks, newest.stem


def run(target=None, dry_run=False, root=ROOT, now=None, defer_mail=False, *, membership_snapshot=None):
    now = now or datetime.now(collector.ET)
    day = target or now.astimezone(collector.ET).date()
    sessions = collector.sessions_for(day, now)
    if not sessions:
        return
    cfg=settings()
    path=root/"data/us_daily"/f"{day}.json"
    previous=load(path) if path.exists() else None
    if previous and old_scoring(previous):
        data=recalculate(path,cfg)
        path=recalculated_path(path)
    else:
        snapshot = previous if previous and previous["schema_version"]==2 else membership_snapshot
        if snapshot is not None:
            if snapshot["date"]!=str(day):
                raise ValueError("历史成分快照日期不匹配")
            cfg,stocks,themes,symbols,sources=archived_plan(snapshot,cfg)
        else:
            members,sources=collector.universe(now.astimezone(collector.ET).date())
            stocks,themes,symbols=collection_plan(members,cfg)
        collector.configure_cache(root)
        tape=Tape(collector.download(symbols,sessions),sessions)
        data=build(tape,build_paths(tape,cfg),len(sessions)-1,stocks,sources,themes,cfg)
        if previous:
            data=preserve(previous,data)
    ready=os.getenv("US_MAIL_CONFIGURED")=="true" if defer_mail else mailer.configured()
    reserve=not dry_run and ready and not data.get("mail_reserved")
    if reserve:
        data["mail_reserved"]=True
    write(path,serialize(data))
    blocks,latest_day=publish_report(root,day)
    if dry_run:
        write(root/"output/us_preview.html",mailer.render(blocks))
    elif reserve and defer_mail:
        write(root/"output/us_mail.txt",processor.markdown(blocks))
        write(root/"output/us_mail.html",mailer.render(blocks))
        with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as f:
            f.write(f"mail_date={day}\n")
    elif reserve:
        mailer.send(day,processor.markdown(blocks),mailer.render(blocks))
    elif not ready:
        logging.info("未配置 SMTP 环境变量，跳过邮件发送")
    logging.info("美东 %s 已归档，个股 %s/%s，最新报告 %s",day,data["stock_count"],data["universe_size"],latest_day)
    return data


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--date",type=parse_date)
    parser.add_argument("--dry-run",action="store_true")
    parser.add_argument("--defer-mail",action="store_true",help=argparse.SUPPRESS)
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format="%(levelname)s %(message)s")
    try:
        run(args.date,args.dry_run,defer_mail=args.defer_mail)
    except Exception as exc:
        logging.error("美股任务失败 (%s)%s",type(exc).__name__,f"：{exc}" if isinstance(exc,ValueError) else "")
        return 1
    return 0


if __name__=="__main__":
    sys.exit(main())
