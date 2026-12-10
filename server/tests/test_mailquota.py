"""1.3.3：寄信額度記在資料庫、照帳號分開算。"""
import smtplib
from datetime import timedelta

from app import config, db, mailer, mailquota

from .conftest import admin_code, admin_verify


def ask(client, i):
    return client.post("/api/auth/request-code", json={"email": f"u{i}@example.com"},
                       headers={"CF-Connecting-IP": f"203.0.113.{i}"}).status_code


def status():
    conn = db.connect()
    try:
        return mailquota.status(conn)
    finally:
        conn.close()


def test_count_survives_restart(client, sent):
    assert ask(client, 1) == 200
    db.init()
    assert status()["used"] == 1


def test_each_account_has_its_own_quota(client, sent, monkeypatch):
    monkeypatch.setattr(config, "MAIL_DAY_LIMIT", 1)
    monkeypatch.setattr(config, "SMTP_USER", "a@gmail.com")
    assert [ask(client, 1), ask(client, 2)] == [200, 429]
    monkeypatch.setattr(config, "SMTP_USER", "b@gmail.com")     # 換帳號：新的額度
    assert [ask(client, 3), ask(client, 4)] == [200, 429]
    monkeypatch.setattr(config, "SMTP_USER", "a@gmail.com")     # 換回來：接著算
    assert ask(client, 5) == 429


def test_rejected_not_counted_and_resume_time(client, sent, fake_clock, monkeypatch):
    monkeypatch.setattr(config, "MAIL_DAY_LIMIT", 2)
    first = int(fake_clock.value.timestamp())
    assert ask(client, 1) == 200
    fake_clock.value += timedelta(hours=1)
    assert [ask(client, i) for i in (2, 3, 4, 5)] == [200, 429, 429, 429]
    s = status()
    assert s["used"] == 2 and s["resume_at"] == first + 24 * 3600
    fake_clock.value += timedelta(hours=23)                     # 第一封滿 24 小時，剛好空出一封
    assert status()["used"] == 1 and status()["resume_at"] is None
    assert [ask(client, 6), ask(client, 7)] == [200, 429]


def test_burst_rejection_keeps_day_quota(client, sent, monkeypatch):
    monkeypatch.setattr(config, "MAIL_LIMIT", 2)
    assert [ask(client, i) for i in range(1, 6)] == [200, 200, 429, 429, 429]
    assert status()["used"] == 2


def test_failed_mail_gives_day_quota_back(client, sent, monkeypatch):
    def boom(*a):
        raise RuntimeError
    monkeypatch.setattr(mailer, "send_code", boom)
    monkeypatch.setattr(config, "MAIL_LIMIT", 3)
    assert [ask(client, i) for i in range(1, 6)] == [502, 502, 502, 429, 429]   # 10 分鐘的還是算，擋轟炸
    assert status()["used"] == 0


def test_same_recipient_capped(client, sent, fake_clock):
    def one(email, i):
        r = client.post("/api/auth/request-code", json={"email": email}, headers={"CF-Connecting-IP": f"203.0.113.{i}"})
        fake_clock.value += timedelta(seconds=config.CODE_RESEND + 1)
        return r.status_code, r.json().get("detail")
    # 同一個 Gmail 的不同寫法算同一個人
    emails = ["abc@gmail.com", "a.bc@gmail.com", "abc+1@gmail.com", "a.b.c@googlemail.com", "ABC@gmail.com", "abc+2@gmail.com"]
    r = [one(e, i) for i, e in enumerate(emails)]
    assert r == [(200, None)] * config.MAIL_TO_LIMIT + [(429, "mail_to_limit")]
    assert one("abd@gmail.com", 9) == (200, None)
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM mail_log WHERE to_hash LIKE '%@%'").fetchone()[0] == 0   # 不記信箱
    conn.close()
    fake_clock.value += timedelta(days=1)
    assert one("abc@gmail.com", 10) == (200, None)


def test_ip_day_limit(client, sent, monkeypatch):
    monkeypatch.setattr(config, "IP_DAY_LIMIT", 3)
    codes = [client.post("/api/auth/request-code", json={"email": f"u{i}@example.com"}).status_code for i in range(5)]
    assert codes == [200, 200, 200, 429, 429] and status()["used"] == 3


def test_site_full_does_not_use_up_ip_day_limit(client, sent, monkeypatch):
    monkeypatch.setattr(config, "IP_DAY_LIMIT", 1)
    monkeypatch.setattr(config, "MAIL_DAY_LIMIT", 0)
    r = client.post("/api/auth/request-code", json={"email": "a@example.com"})
    assert (r.status_code, r.json()["detail"]) == (429, "mail_day_full")
    monkeypatch.setattr(config, "MAIL_DAY_LIMIT", 9)
    assert client.post("/api/auth/request-code", json={"email": "a@example.com"}).status_code == 200


def test_provider_quota_message(client, sent, monkeypatch):
    def boom(*a):
        raise smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded")
    monkeypatch.setattr(mailer, "send_code", boom)
    r = client.post("/api/auth/request-code", json={"email": "a@example.com"})
    assert (r.status_code, r.json()["detail"]) == (502, "mail_day_full")


def test_old_mail_log_gets_column(client):
    conn = db.connect()
    conn.execute("ALTER TABLE mail_log DROP COLUMN to_hash") if conn.execute("SELECT sqlite_version() >= '3.35'").fetchone()[0] else None
    db.init()
    assert "to_hash" in {r[1] for r in conn.execute("PRAGMA table_info(mail_log)")}
    conn.close()


def test_notices_show_quota(client, sent, fake_clock, monkeypatch):
    monkeypatch.setattr(config, "SMTP_USER", "")
    assert admin_verify(client, admin_code(fake_clock)).status_code == 200
    assert client.get("/api/admin/notices").json()["mail"] == {
        "account": "dev", "used": 1, "limit": config.MAIL_DAY_LIMIT, "resume_at": None}


def test_notice_text_in_every_language(client):
    for lang in ("zh-TW", "zh-CN", "ja", "ko", "en"):
        d = client.get(f"/assets/i18n/{lang}.json").json()
        for kind in ("mail_day", "mail_burst", "mail_quota", "mail_auth", "mail_connect"):
            assert d[f"notice.{kind}"] and d[f"notice_help.{kind}"]
        assert all(x in d["notices.mail"] for x in ("{account}", "{used}", "{limit}")) and "{time}" in d["notices.mail_full"]
