"""管理員指定 UID 的顏色與稱號。"""
import sqlite3

from app import admin, config, db
from app.titles import TIER_COLORS, badge_colors, text_on

from .conftest import admin_code, admin_verify, login


def bearer(tok):
    return {"Authorization": f"Bearer {tok}"}


def admin_token(client, fake_clock):
    r = admin_verify(client, admin_code(fake_clock))
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return r.json()["token"]


def test_default_has_no_title(client, sent):
    u = login(client, sent)["user"]
    assert u["title"] == "" and u["title_color"] is None and u["uid_tier"] is None
    assert client.get("/api/users/0").json()["uid_tier"] == "admin"   # 管理員預設樣式還在


def test_admin_sets_and_clears_title(client, sent, fake_clock):
    login(client, sent)
    card_url = client.post("/api/checkin").json()["card_url"]
    plain = client.get(card_url).content
    adm = admin_token(client, fake_clock)

    r = client.put("/api/admin/users/1/title", json={"title": " 首席鼠黑 ", "color": "#3366FF"}, headers=bearer(adm))
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "首席鼠黑" and r.json()["title_color"] == "#3366ff"
    # 公開資料看得到，小卡也重畫了
    u = client.get("/api/users/1").json()
    assert u["title"] == "首席鼠黑" and u["title_color"] == "#3366ff"
    titled = client.get(card_url).content
    assert titled != plain

    # 清除
    r = client.put("/api/admin/users/1/title", json={"title": "", "color": ""}, headers=bearer(adm))
    assert r.json()["title"] == "" and r.json()["title_color"] is None
    assert client.get(card_url).content == plain


def test_title_or_color_alone(client, sent, fake_clock):
    login(client, sent)
    adm = admin_token(client, fake_clock)
    # 只給稱號：顏色用主色
    r = client.put("/api/admin/users/1/title", json={"title": "吱吱"}, headers=bearer(adm)).json()
    assert r["title"] == "吱吱" and r["title_color"] == "#ff8a1f"
    # 只給顏色：沒有稱號
    r = client.put("/api/admin/users/1/title", json={"color": "#000000"}, headers=bearer(adm)).json()
    assert r["title"] == "" and r["title_color"] == "#000000"
    # 管理員自己也可以改
    r = client.put("/api/admin/users/0/title", json={"title": "鼠王", "color": "#ff0000"}, headers=bearer(adm)).json()
    assert r["title"] == "鼠王" and r["uid_tier"] == "admin"


def test_title_validation_and_permission(client, sent, fake_clock):
    tok = login(client, sent)["token"]
    client.cookies.clear()
    # 一般使用者不能設（自己的也不行），沒登入也不行
    assert client.put("/api/admin/users/1/title", json={"title": "x"}, headers=bearer(tok)).status_code == 403
    assert client.put("/api/admin/users/1/title", json={"title": "x"}).status_code == 401
    adm = admin_token(client, fake_clock)
    for body, code in (({"title": "字" * (config.TITLE_MAX + 1)}, "title_too_long"),
                       ({"color": "red"}, "invalid_color"), ({"color": "#12345"}, "invalid_color"),
                       ({"color": "#12345g"}, "invalid_color")):
        r = client.put("/api/admin/users/1/title", json=body, headers=bearer(adm))
        assert r.status_code == 400 and r.json()["detail"] == code, body
    r = client.put("/api/admin/users/999/title", json={"title": "x"}, headers=bearer(adm))
    assert r.status_code == 404 and r.json()["detail"] == "user_not_found"
    assert client.get("/api/users/1").json()["title"] == ""


def test_review_page_shows_uploader_title(client, sent, fake_clock):
    from .test_submissions import upload

    tok = login(client, sent)["token"]
    client.cookies.clear()
    upload(client, tok)
    adm = admin_token(client, fake_clock)
    client.put("/api/admin/users/1/title", json={"title": "投稿王", "color": "#00aa55"}, headers=bearer(adm))
    up = client.get("/api/admin/submissions", headers=bearer(adm)).json()["item"]["uploader"]
    assert up["title"] == "投稿王" and up["title_color"] == "#00aa55"


def test_set_title_cli(client, sent, capsys):
    login(client, sent)
    admin.main(["set-title", "1", "--title", "測試", "--color", "#ABCDEF"])
    assert client.get("/api/users/1").json()["title_color"] == "#abcdef"
    admin.main(["set-title", "1", "--clear"])
    u = client.get("/api/users/1").json()
    assert u["title"] == "" and u["title_color"] is None


def test_text_colour_follows_brightness():
    assert text_on((255, 209, 102)) == (42, 20, 0)      # 亮底用深色字
    assert text_on((0, 0, 0)) == (255, 255, 255)        # 暗底用白字
    assert text_on((51, 102, 255)) == (255, 255, 255)


def test_old_database_gets_new_columns(client, sent):
    """已經在跑的資料庫（沒有 title 欄位）重啟後自動補欄位，資料不動。"""
    login(client, sent)
    conn = sqlite3.connect(db.db_path(), isolation_level=None)
    conn.execute("ALTER TABLE users DROP COLUMN title")
    conn.execute("ALTER TABLE users DROP COLUMN title_color")
    conn.close()
    db.init()
    u = client.get("/api/me").json()
    assert u["title"] == "" and u["title_color"] is None and u["uid_str"] == "00000001"


def test_assigned_color_beats_rank_color(client, sent):
    login(client, sent)
    conn = db.connect()
    user = conn.execute("SELECT * FROM users WHERE uid = 1").fetchone()
    assert badge_colors(user, {1: "gold"}) == TIER_COLORS["gold"]
    conn.execute("UPDATE users SET title_color = '#000000' WHERE uid = 1")
    user = conn.execute("SELECT * FROM users WHERE uid = 1").fetchone()
    conn.close()
    assert badge_colors(user, {1: "gold"}) == ((0, 0, 0), (255, 255, 255))


def test_card_redrawn_when_rank_changes(client, sent):
    login(client, sent)
    r = client.post("/api/checkin").json()
    gold = client.get(r["card_url"]).content
    cards = config.DATA_DIR / "cards" / "1"
    assert [p.name.split(".")[-2] for p in cards.iterdir()] == ["gold"]
    # 有人簽到和吱吱都超過他：變第二名
    login(client, sent, "b@example.com")
    conn = db.connect()
    conn.execute("UPDATE users SET clicks = 99 WHERE uid = 2")
    for d in ("2026-10-01", "2026-10-02"):
        conn.execute("INSERT INTO checkins(uid, day, created_at) VALUES (2, ?, 0)", (d,))
    conn.close()
    assert client.get(r["card_url"]).content != gold
    assert [p.name.split(".")[-2] for p in cards.iterdir()] == ["silver"]
