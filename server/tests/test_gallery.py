"""1.4.0：圖庫頁（看圖、下載）、取消投稿、刪除紀錄、申請下架。"""
import sqlite3

import pytest
from PIL import Image

from app import checkin, config, db

from .conftest import login
from .test_memes import adm, put  # noqa: F401
from .test_submissions import bearer, upload


@pytest.fixture
def tok(client, sent):
    t = login(client, sent)["token"]
    client.cookies.clear()
    return t


def mine(client, tok):
    return client.get("/api/submissions", headers=bearer(tok)).json()


def names(client, tok):
    return [m["name"] for m in client.get("/api/gallery", headers=bearer(tok)).json()["items"]]


def submit(client, tok):
    return upload(client, tok).json()["item"]["id"]


def approved(client, tok, adm):
    sid = submit(client, tok)
    return sid, client.post(f"/api/admin/submissions/{sid}/approve", headers=adm).json()["meme"]


def ask(client, tok, sid):
    return client.post(f"/api/submissions/{sid}/takedown", headers=bearer(tok))


def review(client, adm, sid, approve):
    return client.post(f"/api/admin/submissions/{sid}/takedown", headers=adm, json={"approve": approve})


# ---------- 看圖、下載 ----------

def test_login_required(client):
    for path in ("/api/gallery", "/api/gallery/test.png", "/api/gallery/test.png/thumb"):
        assert client.get(path).status_code == 401
    assert client.get("/gallery").status_code == 200 and client.get("/upload").status_code == 200


def test_view_and_download(client, tok, adm):
    put(client, adm, "test.png", source="x@sahik")
    it = client.get("/api/gallery", headers=bearer(tok)).json()["items"]
    assert len(it) == 1 and set(it[0]) == {"name", "source", "image_url", "thumb_url"} and it[0]["source"] == "x@sahik"
    r = client.get(it[0]["image_url"], headers=bearer(tok))
    assert r.headers["content-type"] == "image/png" and "content-disposition" not in r.headers
    r = client.get(it[0]["image_url"] + "&download=1", headers=bearer(tok))
    assert r.headers["content-disposition"] == 'attachment; filename="test.png"'
    assert client.get(it[0]["thumb_url"], headers=bearer(tok)).headers["content-type"] == "image/webp"


def test_odd_file_names(client, tok):
    Image.new("RGB", (10, 10)).save(config.MEME_DIR / "怪 名#1%.png")
    it = [m for m in client.get("/api/gallery", headers=bearer(tok)).json()["items"] if m["name"].startswith("怪")][0]
    assert client.get(it["image_url"], headers=bearer(tok)).status_code == 200
    assert client.get(it["image_url"] + "&download=1", headers=bearer(tok)).status_code == 200
    assert client.get(it["thumb_url"], headers=bearer(tok)).status_code == 200


def test_hidden_not_visible(client, tok, adm):
    put(client, adm, "test.png", hidden=True)
    assert names(client, tok) == []
    for path in ("/api/gallery/test.png", "/api/gallery/test.png?download=1", "/api/gallery/test.png/thumb"):
        assert client.get(path, headers=bearer(tok)).status_code == 404


@pytest.mark.parametrize("name", ["nope.png", "..%2Fzhiwu.db", "%2e%2e%2fdata%2fzhiwu.db", ".hidden.png"])
def test_bad_names(client, tok, name):
    assert client.get(f"/api/gallery/{name}", headers=bearer(tok)).status_code == 404


# ---------- 取消投稿、刪除紀錄 ----------

def test_cancel_gives_quota_back(client, tok, adm):
    sid = submit(client, tok)
    path = next((config.DATA_DIR / "submissions").glob(f"{sid}.*"))
    r = client.delete(f"/api/submissions/{sid}", headers=bearer(tok))
    assert r.status_code == 200 and r.json()["used"] == 0 and not path.exists()
    assert mine(client, tok)["items"] == []
    assert client.delete(f"/api/submissions/{sid}", headers=bearer(tok)).status_code == 404
    assert client.post(f"/api/admin/submissions/{sid}/approve", headers=adm).status_code == 404   # 管理員那邊剛好開著
    assert client.get("/api/admin/submissions", headers=adm).json() == {"item": None, "pending": 0}


def test_delete_rejected_keeps_quota_used(client, tok, adm):
    sid = submit(client, tok)
    client.post(f"/api/admin/submissions/{sid}/reject", headers=adm)
    it = mine(client, tok)["items"][0]
    assert it["state"] == "rejected" and it["image_url"] is None and it["thumb_url"] is None
    assert client.delete(f"/api/submissions/{sid}", headers=bearer(tok)).json()["used"] == 1
    assert mine(client, tok)["items"] == []
    assert client.delete(f"/api/submissions/{sid}", headers=bearer(tok)).status_code == 404


def test_only_owner(client, sent, tok, adm):
    sid = submit(client, tok)
    other = login(client, sent, "b@example.com")["token"]
    client.cookies.clear()
    assert client.delete(f"/api/submissions/{sid}", headers=bearer(other)).status_code == 404
    client.post(f"/api/admin/submissions/{sid}/approve", headers=adm)
    assert ask(client, other, sid).status_code == 404
    assert review(client, bearer(other), sid, True).status_code == 403
    assert client.delete(f"/api/submissions/{sid}").status_code == 401


# ---------- 申請下架 ----------

def test_takedown_approved(client, tok, adm):
    sid, meme = approved(client, tok, adm)
    assert client.delete(f"/api/submissions/{sid}", headers=bearer(tok)).status_code == 409   # 已加入的不能自己刪
    assert ask(client, tok, sid).json()["state"] == "takedown"
    assert ask(client, tok, sid).status_code == 409
    assert meme in names(client, tok)   # 管理員同意前還在
    q = client.get("/api/admin/submissions", headers=adm).json()
    assert q["pending"] == 1 and q["item"]["kind"] == "takedown" and q["item"]["id"] == sid
    assert client.get("/api/me", headers=adm).json()["pending_reviews"] == 1
    assert client.get(q["item"]["image_url"], headers=adm).status_code == 200
    assert client.post(f"/api/admin/submissions/{sid}/reject", headers=adm).status_code == 409   # 不能走一般的拒絕

    r = review(client, adm, sid, True).json()
    assert r["state"] == "hidden" and r["pending"] == 0
    assert meme not in names(client, tok) and meme not in checkin.list_memes()
    it = mine(client, tok)["items"][0]
    assert it["state"] == "hidden" and client.get(it["thumb_url"], headers=bearer(tok)).status_code == 200
    assert review(client, adm, sid, True).status_code == 409 and ask(client, tok, sid).status_code == 409
    put(client, adm, meme, hidden=False)   # 管理員重新上架：可以再申請
    assert mine(client, tok)["items"][0]["state"] == "approved"


def test_takedown_denied_is_final(client, tok, adm):
    sid, meme = approved(client, tok, adm)
    ask(client, tok, sid)
    assert review(client, adm, sid, False).json()["state"] == "denied"
    assert meme in names(client, tok) and ask(client, tok, sid).status_code == 409
    assert client.get("/api/admin/submissions", headers=adm).json()["pending"] == 0


def test_admin_hiding_resolves_request(client, tok, adm):
    sid, meme = approved(client, tok, adm)
    ask(client, tok, sid)
    put(client, adm, meme, hidden=True)
    assert client.get("/api/admin/submissions", headers=adm).json()["pending"] == 0
    put(client, adm, meme, hidden=False)
    assert client.get("/api/admin/submissions", headers=adm).json()["pending"] == 0


def test_queue_mixes_uploads_and_takedowns(client, tok, adm):
    sid, _ = approved(client, tok, adm)
    new = submit(client, tok)
    ask(client, tok, sid)
    q = client.get("/api/admin/submissions", headers=adm).json()
    assert q["pending"] == 2 and (q["item"]["id"], q["item"]["kind"]) == (sid, "takedown")
    review(client, adm, sid, False)
    q = client.get("/api/admin/submissions", headers=adm).json()
    assert (q["item"]["id"], q["item"]["kind"]) == (new, "upload")
    assert review(client, adm, new, True).status_code == 409


def test_upgrade_adds_column(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "ADMIN_LOGIN", "")
    conn = sqlite3.connect(tmp_path / "zhiwu.db")
    conn.execute("CREATE TABLE submissions (id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, day TEXT NOT NULL, "
                 "ext TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', meme TEXT, source TEXT NOT NULL DEFAULT '', "
                 "created_at INTEGER NOT NULL, reviewed_at INTEGER)")
    conn.execute("INSERT INTO submissions(uid, day, ext, created_at) VALUES (1, '2026-11-21', 'jpg', 1)")
    conn.commit()
    conn.close()
    db.init()
    conn = db.connect()
    assert conn.execute("SELECT takedown FROM submissions").fetchone()[0] == ""
    conn.close()
