"""1.4.0：寄驗證信前的 Turnstile 真人驗證。"""
import pytest

from app import captcha, config, db


@pytest.fixture
def ts(monkeypatch):
    """開啟 Turnstile；改 box["r"] 決定 Cloudflare 回什麼，box["tokens"] 是問過的 token。"""
    monkeypatch.setattr(config, "TURNSTILE_SITE_KEY", "site-key")
    monkeypatch.setattr(config, "TURNSTILE_SECRET", "top-secret")
    box = {"r": {"success": True}, "tokens": []}

    def fake(token):
        box["tokens"].append(token)
        if isinstance(box["r"], Exception):
            raise box["r"]
        return box["r"]
    monkeypatch.setattr(captcha, "_verify", fake)
    return box


def ask(client, **kw):
    r = client.post("/api/auth/request-code", json={"email": "a@example.com", **kw})
    return r.status_code, r.json().get("detail")


def rows(table):
    conn = db.connect()
    try:
        return [tuple(r) for r in conn.execute(f"SELECT {'kind, detail' if table == 'notices' else 'id'} FROM {table}")]
    finally:
        conn.close()


def test_off_by_default(client, sent):
    assert ask(client) == (200, None)
    r = client.get("/")
    assert "cloudflare" not in r.headers["content-security-policy"] and 'name="turnstile-key" content=""' in r.text


def test_on(client, sent, ts):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self' https://challenges.cloudflare.com;" in csp and "frame-src https://challenges.cloudflare.com" in csp
    assert 'content="site-key"' in r.text and "top-secret" not in r.text
    assert ask(client, captcha="tok") == (200, None) and ts["tokens"] == ["tok"]


@pytest.mark.parametrize("token", ["", "x" * 2049])
def test_bad_token_never_asks_cloudflare(client, sent, ts, token):
    assert ask(client, captcha=token) == (403, "captcha_failed")
    assert ts["tokens"] == [] and sent == {} and rows("mail_log") == [] and rows("notices") == []


@pytest.mark.parametrize("r,notice", [
    ({"success": False, "error-codes": ["timeout-or-duplicate"]}, []),
    ({"success": "yes", "error-codes": ["invalid-input-response"]}, []),
    ({"success": False, "error-codes": ["invalid-input-secret"]}, [("captcha_error", "invalid-input-secret")]),
    (TimeoutError("x"), [("captcha_error", "TimeoutError")]),
])
def test_rejected(client, sent, ts, r, notice):
    ts["r"] = r
    assert ask(client, captcha="tok") == (403, "captcha_failed")
    assert sent == {} and rows("mail_log") == [] and rows("notices") == notice
