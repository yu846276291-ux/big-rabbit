"""US report presentation and optional SMTP delivery."""
import html
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage


def render(blocks):
    def escape(value):
        return html.escape(str(value))
    parts=[]
    for kind, body in blocks:
        if kind != "table":
            parts.append(f"<{kind}>{escape(body)}</{kind}>")
            continue
        headers, rows=body
        head="".join(f"<th>{escape(x)}</th>" for x in headers)
        lines=["<tr>"+"".join(f"<td>{escape(x)}</td>" for x in row)+"</tr>" for row in rows]
        parts.append(f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{''.join(lines)}</tbody></table></div>")
    return """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>美股收盘复盘</title><style>body{font:16px/1.55 system-ui,sans-serif;color:#162d38;margin:1em auto;padding:0 1em;max-width:56em}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:.4em;border-bottom:1px solid #ccd7dc}
th{background:#eef4f6}h2{border-bottom:2px solid #39716c}</style><body>"""+"\n".join(parts)+"</body></html>\n"


def configured():
    return all(os.getenv(k,"").strip() for k in ("SMTP_HOST","SMTP_PORT","SMTP_USER","SMTP_PASS")) and any(
        s.strip() for s in os.getenv("MAIL_TO","").split(","))


def send(day, plain, rich):
    if not configured():
        logging.info("未配置 SMTP 环境变量，跳过邮件发送")
        return
    msg=EmailMessage()
    msg["Subject"]=f"【美股收盘复盘】{day}"
    msg["From"]=os.environ["SMTP_USER"]
    recipients=[s.strip() for s in os.environ["MAIL_TO"].split(",") if s.strip()]
    msg["To"]=", ".join(recipients)
    msg.set_content(plain)
    msg.add_alternative(rich, subtype="html")
    with smtplib.SMTP_SSL(os.environ["SMTP_HOST"],int(os.environ["SMTP_PORT"]),timeout=30,
                          context=ssl.create_default_context()) as server:
        server.login(msg["From"], os.environ["SMTP_PASS"])
        if server.send_message(msg,to_addrs=recipients):
            raise RuntimeError("部分收件人投递失败")


if __name__ == "__main__":
    from datetime import date
    from pathlib import Path

    day = date.fromisoformat(os.environ["US_MAIL_DATE"])
    try:
        send(day, Path("output/us_mail.txt").read_text(encoding="utf-8"),
             Path("output/us_mail.html").read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"美股邮件投递未确认（{type(exc).__name__}）") from None
