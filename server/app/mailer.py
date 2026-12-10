"""寄送驗證碼。改寫自 RhyculatorServer/Verify_email/main.py 的 send_email()，改成通用 SMTP。

寄信是容器主動連出去（smtp.gmail.com:465 等），不經過 cloudflared tunnel，不用額外開 port。
"""
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from . import config
from .i18n import t

# 寄信服務說額度用完了。Gmail：550 5.4.5 Daily user sending limit exceeded；SES：454 Throttling failure
_QUOTA = re.compile(r"\b5\.4\.5\b|\b(?:sending|daily)\b.{0,30}\b(?:limit|quota)\b|throttling", re.I | re.S)
_ENHANCED = re.compile(r"\b[245]\.\d{1,3}\.\d{1,3}\b")


def send_code(to_email: str, code: str, lang: str) -> None:
    # 本地開發沒有設定 SMTP 帳密時，直接把驗證碼印在 log
    if not config.SMTP_USER or not config.SMTP_PASSWORD:
        print(f"[DEV] verify code for {to_email}: {code}", flush=True)
        return

    msg = EmailMessage()
    msg["Subject"] = t(lang, "mail.subject", code=code)
    # Gmail：MAIL_FROM 要先在「以這個地址寄送郵件」加入別名，否則 Gmail 會改回帳號本身
    msg["From"] = formataddr(("吱鼯計畫", config.MAIL_FROM))
    msg["To"] = to_email
    msg["Message-ID"] = make_msgid(domain=config.MAIL_FROM.rpartition("@")[2] or None)
    msg.set_content(t(lang, "mail.body", code=code, url=config.PUBLIC_URL))

    ctx = ssl.create_default_context()
    if config.SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15, context=ctx)
    else:
        smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        smtp.starttls(context=ctx)
    with smtp:
        smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.send_message(msg)


def why_failed(e: Exception) -> tuple[str, str]:
    """寄信失敗的原因：(通知的種類, 細節)。細節只留錯誤代碼，伺服器的原文可能有收件人的信箱。"""
    code, text = getattr(e, "smtp_code", None), getattr(e, "smtp_error", b"")
    if isinstance(e, smtplib.SMTPRecipientsRefused) and e.recipients:
        code, text = next(iter(e.recipients.values()))
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    if _QUOTA.search(text):
        kind = "mail_quota"
    elif isinstance(e, smtplib.SMTPAuthenticationError):
        kind = "mail_auth"
    elif isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError)) or (
            isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException)):   # SMTPException 也是 OSError
        kind = "mail_connect"
    else:
        kind = "mail_failed"
    enhanced = _ENHANCED.search(text)
    parts = (config.SMTP_USER, type(e).__name__, str(code or ""), enhanced[0] if enhanced else "")
    return kind, " · ".join(p for p in parts if p)
