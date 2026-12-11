"""寄信額度。記在資料庫，重啟不會歸零。

- 24 小時：照寄信帳號（SMTP_USER）分開算，只算真的寄出去的。換帳號就是新的額度，換回來會接著算
- 10 分鐘：全站合計，寄失敗的也算（擋轟炸）
- 同一個收件人：24 小時最多 MAIL_TO_LIMIT 封，擋拿別人的信箱一直寄
"""
import hashlib
import sqlite3

from . import clock, config
from .db import transaction


def account() -> str:
    return config.SMTP_USER or "dev"


def day_used(conn: sqlite3.Connection, now: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM mail_log WHERE account = ? AND ok = 1 AND sent_at > ?",
                        (account(), now - config.MAIL_DAY_WINDOW)).fetchone()[0]


def to_hash(email: str) -> str:
    """同一個信箱的不同寫法算同一個：+ 後面不算，Gmail 的點不算。"""
    name, _, domain = email.strip().lower().rpartition("@")
    name = name.split("+")[0] or name
    if domain in ("gmail.com", "googlemail.com"):
        name, domain = name.replace(".", ""), "gmail.com"
    return hashlib.sha256(f"{name}@{domain}".encode()).hexdigest()


def record(conn: sqlite3.Connection, email: str) -> int:
    return conn.execute("INSERT INTO mail_log(account, sent_at, to_hash) VALUES (?, ?, ?)",
                        (account(), clock.ts(), to_hash(email))).lastrowid


def take(conn: sqlite3.Connection, email: str) -> tuple[int, str]:
    """寄信前先佔一封：(編號, "")。額度不夠：(0, "mail_to"、"mail_day" 或 "mail_burst")，被擋的不算額度。"""
    now = clock.ts()
    with transaction(conn):
        conn.execute("DELETE FROM mail_log WHERE sent_at <= ?",
                     (now - max(config.MAIL_DAY_WINDOW, config.MAIL_WINDOW),))
        to = conn.execute("SELECT COUNT(*) FROM mail_log WHERE to_hash = ? AND ok = 1 AND sent_at > ?",
                          (to_hash(email), now - config.MAIL_DAY_WINDOW)).fetchone()[0]
        if to >= config.MAIL_TO_LIMIT:
            return 0, "mail_to"
        if day_used(conn, now) >= config.MAIL_DAY_LIMIT:
            return 0, "mail_day"
        burst = conn.execute("SELECT COUNT(*) FROM mail_log WHERE sent_at > ?",
                             (now - config.MAIL_WINDOW,)).fetchone()[0]
        if burst >= config.MAIL_LIMIT:
            return 0, "mail_burst"
        return record(conn, email), ""


def failed(conn: sqlite3.Connection, mail_id: int) -> None:
    """沒寄成功，把 24 小時的額度還回去。"""
    conn.execute("UPDATE mail_log SET ok = 0 WHERE id = ?", (mail_id,))


def status(conn: sqlite3.Connection) -> dict:
    """系統資訊用的（sysinfo.py）。resume_at：額度用完時，最早什麼時候能再寄。"""
    now = clock.ts()
    used, resume = day_used(conn, now), None
    if used >= config.MAIL_DAY_LIMIT:
        row = conn.execute(
            "SELECT sent_at FROM mail_log WHERE account = ? AND ok = 1 AND sent_at > ? ORDER BY sent_at LIMIT 1 OFFSET ?",
            (account(), now - config.MAIL_DAY_WINDOW, used - config.MAIL_DAY_LIMIT)).fetchone()
        resume = row["sent_at"] + config.MAIL_DAY_WINDOW if row else None
    return {"account": account(), "used": used, "limit": config.MAIL_DAY_LIMIT, "resume_at": resume}
