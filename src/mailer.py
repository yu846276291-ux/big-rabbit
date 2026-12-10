"""Mobile HTML and optional SMTP over TLS."""
import html
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

from processor import fmt


def render_html(blocks):
    def esc(value):
        return html.escape(str(value), quote=True)
    parts = []
    for kind, data in blocks:
        if kind != "table":
            parts.append(f"<{kind}>{esc(data)}</{kind}>")
            continue
        headers, rows = data
        wide = len(headers) >= 4
        th = "".join(f'<th scope="col">{esc(label)}</th>' for label in headers)
        body = []
        for row in rows:
            cells = []
            for key, value in zip(headers, row, strict=True):
                label = f'<span class="label">{esc(key)} </span>' if wide else ""
                cells.append(f"<td>{label}{esc(value)}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
        parts.append(f'<table class="{"wide" if wide else "narrow"}"><thead><tr>{th}</tr></thead>'
                     f'<tbody>{"".join(body)}</tbody></table>')
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>A股收盘复盘</title>
<style>
body{margin:0;background:#f3f6f7;color:#162b32;font:16px/1.6 system-ui,sans-serif}
main{max-width:760px;margin:auto;background:white;padding:22px}h1{font-size:24px}h2{font-size:20px;border-bottom:2px solid #217365;margin-top:32px}
h3{font-size:17px}h4{font-size:16px}p{margin:8px 0}table{border-collapse:collapse;width:100%;margin-bottom:18px}
th,td{text-align:left;border-bottom:1px solid #d8e2e1;padding:6px;overflow-wrap:anywhere}th{background:#e7f1ee}
.label{display:none}@media(max-width:520px){main{padding:14px}.wide thead{display:none}.wide tr{display:block;border:1px solid #d8e2e1;margin-bottom:8px}
.wide td{display:block;padding:4px 9px}.wide .label{display:inline-block;min-width:38%;color:#405e61}}
</style></head><body><main>""" + "\n".join(parts) + "</main></body></html>\n"


def missing_settings():
    missing = [k for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS") if not os.getenv(k, "").strip()]
    if not any(addr.strip() for addr in os.getenv("MAIL_TO", "").split(",")):
        missing.append("MAIL_TO")
    return missing


def configured():
    return not missing_settings()


def send(day, plain, rich):
    keys = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "MAIL_TO")
    host, port, user, password, to = (os.environ.get(k, "") for k in keys)
    recipients = [addr.strip() for addr in to.split(",") if addr.strip()]
    if not (all(value.strip() for value in (host, port, user, password)) and recipients):
        logging.info("未配置 SMTP 环境变量，跳过邮件发送")
        return
    m = day["market"]
    height = fmt(m["max_streak"]) + "板" if m["max_streak"] is not None else "暂缺"
    msg = EmailMessage()
    msg["Subject"] = f"【A股资金复盘】{day['date']} | 成交{m['turnover_trillion']:.2f}万亿 | 最高{height}"
    msg["From"], msg["To"] = user, ", ".join(recipients)
    msg.set_content(plain)
    msg.add_alternative(rich, subtype="html")
    with smtplib.SMTP_SSL(host.strip(), int(port), timeout=30, context=ssl.create_default_context()) as server:
        server.login(user, password)
        refused = server.send_message(msg, to_addrs=recipients)
        if refused:
            raise RuntimeError(f"{len(refused)} 个收件人被 SMTP 服务器拒收")
    logging.info("邮件已提交至 SMTP 服务器")


if __name__ == "__main__":
    import json
    import sys
    from datetime import date
    from pathlib import Path

    if sys.argv[1:] == ["--check-config"]:
        missing = missing_settings()
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("configured=" + ("false" if missing else "true"), file=out)
            print("missing=" + ", ".join(missing), file=out)
        raise SystemExit(0)
    target = date.fromisoformat(sys.argv[1])
    snapshot = json.loads(Path(f"data/daily/{target}.json").read_text(encoding="utf-8"))
    if snapshot.get("mail_delivery") != "reserved" or snapshot["date"] != str(target):
        raise SystemExit("邮件尚未预留")
    if not configured():
        raise SystemExit("已预留邮件的 SMTP 配置不完整，投递未执行")
    try:
        send(snapshot, Path("output/mail.txt").read_text(encoding="utf-8"), Path("output/mail.html").read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"邮件投递未确认（{type(exc).__name__}），请核查 SMTP 日志") from None
