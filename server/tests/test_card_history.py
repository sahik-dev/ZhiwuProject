"""1.4.1：小卡可以放到 /card（另一顆硬碟），過去的小卡當歷史紀錄不重畫。"""
import os
import threading
import time

import pytest
from PIL import Image

from app import admin, card, config, db

from .conftest import admin_code, admin_verify, login


@pytest.fixture
def mount(tmp_path, monkeypatch):
    """假裝 /card 有掛。"""
    path = tmp_path / "hdd"
    path.mkdir()
    monkeypatch.setattr(config, "CARD_MOUNT", path)
    real = os.path.ismount
    monkeypatch.setattr(os.path, "ismount", lambda p: True if str(p) == str(path) else real(p))
    return path


def names(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def old_dir():
    return config.DATA_DIR / "cards" / "1"


def checkin(client, sent):
    login(client, sent)
    r = client.post("/api/checkin").json()
    assert client.get(r["card_url"]).status_code == 200
    return r


def add_clicks(n, uid=1):
    conn = db.connect()
    conn.execute("UPDATE users SET clicks = clicks + ? WHERE uid = ?", (n, uid))
    conn.close()


def test_without_mount_stays_in_data(client, sent):
    checkin(client, sent)
    assert len(names(old_dir())) == 1


def test_new_cards_go_to_mount(client, sent, mount):
    checkin(client, sent)
    assert len(names(mount / "1")) == 1 and names(old_dir()) == []


def test_unwritable_mount_falls_back(client, sent, mount, monkeypatch):
    real = os.access
    monkeypatch.setattr(os, "access", lambda p, mode, **k: False if str(p) == str(mount) else real(p, mode, **k))
    checkin(client, sent)
    assert names(mount) == [] and len(names(old_dir())) == 1


def test_move_all(client, sent, tmp_path, monkeypatch):
    r = checkin(client, sent)
    before = client.get(r["card_url"]).content
    (old_dir() / "half.tmp").write_bytes(b"x")          # 上次畫到一半
    path = tmp_path / "hdd"
    path.mkdir()
    monkeypatch.setattr(config, "CARD_MOUNT", path)
    monkeypatch.setattr(os.path, "ismount", lambda p: str(p) == str(path))
    card.move_all()
    assert not old_dir().exists() and len(names(path / "1")) == 1
    assert client.get(r["card_url"]).content == before
    card.move_all()                                     # 再跑一次沒事


def test_move_continues_after_interruption(client, sent, mount):
    for uid, day in (("1", "2026-11-01"), ("1", "2026-11-02"), ("2", "2026-11-01")):
        d = config.DATA_DIR / "cards" / uid
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{day}.v3.c5.default.png").write_bytes(f"{uid}{day}".encode())
    (mount / "1").mkdir()
    (mount / "1" / "2026-11-01.v3.c5.default.png").write_bytes(b"already")   # 複製完、還沒刪舊的就斷電
    (mount / "1" / "abc.tmp").write_bytes(b"half")                           # 複製到一半
    card.stop_moving.set()
    card.move_all()
    assert names(mount / "2") == []                                          # 關機中就不搬
    card.stop_moving.clear()
    card.move_all()
    assert (mount / "1" / "2026-11-01.v3.c5.default.png").read_bytes() == b"already"
    assert (mount / "1" / "2026-11-02.v3.c5.default.png").read_bytes() == b"12026-11-02"
    assert names(mount / "2") == ["2026-11-01.v3.c5.default.png"]
    assert list((config.DATA_DIR / "cards").glob("*/*")) == []


def test_old_card_is_moved_not_redrawn_when_opened_first(client, sent, fake_clock, tmp_path, monkeypatch):
    """還沒搬到的小卡先被人打開：要搬過去，不能當作沒有又重畫一張。"""
    r = checkin(client, sent)
    before = client.get(r["card_url"]).content
    fake_clock.set("2026-11-22T11:00:00+08:00")
    add_clicks(50)
    path = tmp_path / "hdd"
    path.mkdir()
    monkeypatch.setattr(config, "CARD_MOUNT", path)
    monkeypatch.setattr(os.path, "ismount", lambda p: str(p) == str(path))
    assert client.get(r["card_url"]).content == before
    assert ".c1." in names(path / "1")[0] and not old_dir().exists()


def test_past_cards_never_change(client, sent, fake_clock):
    r = checkin(client, sent)
    before = client.get(r["card_url"]).content
    fake_clock.set("2026-11-22T11:00:00+08:00")
    today = client.post("/api/checkin").json()
    new = client.get(today["card_url"]).content
    add_clicks(99)
    client.patch("/api/me", json={"display_name": "新名字"})
    assert client.get(r["card_url"]).content == before           # 昨天的：次數、名字都不變
    assert client.get(today["card_url"]).content != new          # 今天的：照樣更新
    assert len(names(old_dir())) == 2


def test_today_until_4am(client, sent, fake_clock):
    r = checkin(client, sent)
    before = client.get(r["card_url"]).content
    fake_clock.set("2026-11-22T03:59:00+08:00")                  # 還算同一天
    add_clicks(1)
    after = client.get(r["card_url"]).content
    assert after != before
    fake_clock.set("2026-11-22T04:00:00+08:00")
    add_clicks(1)
    assert client.get(r["card_url"]).content == after


def test_new_source_redraws_past_with_same_clicks(client, sent, fake_clock):
    r = checkin(client, sent)
    before = client.get(r["card_url"]).content
    fake_clock.set("2026-11-22T11:00:00+08:00")
    add_clicks(99)
    client.cookies.clear()
    assert admin_verify(client, admin_code(fake_clock)).status_code == 200
    assert client.put("/api/admin/memes/test.png", json={"source": "x@sahik"}).status_code == 200
    assert client.get(r["card_url"]).content != before
    assert [n.split(".")[2:4] for n in names(old_dir())] == [["c1", "gold"]]
    again = client.get(r["card_url"]).content
    add_clicks(1)
    assert client.get(r["card_url"]).content == again


def test_grant_uid_keeps_cards(client, sent, mount):
    r = checkin(client, sent)
    d = mount / "1"
    (d / "2026-11-01.v3.c5.default.png").write_bytes(b"old")
    admin.main(["grant-uid", "a@example.com", "777"])
    assert not d.exists() and names(mount / "777") == ["2026-11-01.v3.c5.default.png"]   # 今天的要重畫（UID 變了）
    assert client.get(f"/card/00000777/{r['day']}.png").status_code == 200


def test_reset_only_deletes_cards(client, sent, mount):
    checkin(client, sent)
    (mount / "my-photos").mkdir()
    (mount / "my-photos" / "a.jpg").write_bytes(b"x")
    admin.main(["reset-progress", "--yes"])
    assert names(mount) == ["my-photos"] and names(mount / "my-photos") == ["a.jpg"]


def test_draws_at_most_two_at_once(client, sent, monkeypatch):
    peak, running, lock = [0], [0], threading.Lock()

    def slow(*a, **k):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return Image.new("RGB", (10, 10))
    monkeypatch.setattr(card, "render", slow)
    conn = db.connect()
    for uid in range(1, 9):
        conn.execute("INSERT INTO users(uid, email, display_name, lang, created_at) VALUES (?, ?, 'x', 'ja', 0)",
                     (uid, f"u{uid}@example.com"))
        conn.execute("INSERT INTO checkins(uid, day, created_at) VALUES (?, '2026-11-21', 0)", (uid,))
    conn.close()

    def get(uid):
        c = db.connect()
        try:
            assert card.card_path(c, uid, "2026-11-21").exists()
        finally:
            c.close()
    ts = [threading.Thread(target=get, args=(u,)) for u in range(1, 9)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert peak[0] == config.CARD_DRAWS
