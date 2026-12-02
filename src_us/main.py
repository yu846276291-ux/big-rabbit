"""Run as python src_us/main.py or python -m src_us.main."""
import argparse
import json
import logging
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if __package__ in (None,""):
    sys.path.insert(0,str(ROOT))

from src_us import collector, mailer, processor


def parse_date(s):
    if not re.fullmatch(r"[0-9]{8}",s):
        raise argparse.ArgumentTypeError("日期应为 YYYYMMDD")
    try:
        return datetime.strptime(s,"%Y%m%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期无效") from exc


def write(path, text):
    data=text.encode("utf-8")
    if path.exists() and path.read_bytes()==data:
        return
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        f.write(data)
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def load(path):
    data=json.loads(path.read_text(encoding="utf-8"))
    if data["date"]!=path.stem or data["schema_version"]!=1:
        raise ValueError(f"美股归档格式异常 {path.name}")
    return data


def run(target=None,dry_run=False,root=ROOT,now=None,defer_mail=False):
    now=now or datetime.now(collector.ET)
    day=target or now.astimezone(collector.ET).date()
    sessions=collector.sessions_for(day,now)
    if not sessions:
        return
    stocks,sources=collector.universe(now.astimezone(collector.ET).date())
    symbols=sorted(set(stocks) | collector.BENCHMARKS.keys() | collector.MACRO.keys() |
                   collector.SECTORS.keys() | collector.THEMES.keys())
    collector.yf.set_tz_cache_location(str(root/"output/us-yf-cache"))
    data=processor.snapshot(collector.download(symbols,sessions),sessions,stocks,sources)
    folder=root/"data/us_daily"
    path=folder/f"{day}.json"
    if path.exists():
        previous=load(path)
        if set(data["stock_missing"]) - set(previous["stock_missing"]):
            raise ValueError("本次成分股报价缺少此前有效的证券，保留已有归档")
        for ticker,obs in previous["macro"].items():
            if data["macro"][ticker] is None:
                data["macro"][ticker]=obs
        if previous.get("mail_reserved"):
            data["mail_reserved"]=True
        if all(previous.get(k)==v for k,v in data.items() if k!="universe_sources"):
            data["universe_sources"]=previous["universe_sources"]
    ready=os.getenv("US_MAIL_CONFIGURED")=="true" if defer_mail else mailer.configured()
    reserve=not dry_run and ready and not data.get("mail_reserved")
    if reserve:
        data["mail_reserved"]=True
    write(path,json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    history=[load(p) for p in sorted(folder.glob("????-??-??.json"))]
    latest=root/"us_latest_report.md"
    generated=datetime.now(collector.BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    blocks=processor.report(history,generated)
    content=processor.markdown(blocks)
    if latest.exists():
        old=latest.read_text(encoding="utf-8")
        stamp=re.search(r"^生成时间（北京时间）：(.+)$",old,re.M)
        if stamp and content.replace("生成时间（北京时间）："+generated,stamp[0],1)==old:
            content=old
            blocks=processor.report(history,stamp[1])
    write(latest,content)
    if history[-1]["date"]!=str(day):
        blocks=processor.report([d for d in history if d["date"]<=str(day)],generated)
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
    logging.info("美东 %s 已归档，个股 %s/%s，最新报告 %s",day,data["stock_count"],data["universe_size"],history[-1]["date"])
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
