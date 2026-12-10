"""1.4.0：正在吱的人次數先記在記憶體，停下來才寫回資料庫。"""
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import anticheat, clicks, config, db

from .conftest import login
from .test_zhi import frozen  # noqa: F401


@pytest.fixture
def now(monkeypatch):
    t = [5000.0]
    monkeypatch.setattr(clicks, "_now", lambda: t[0])
    return t


@pytest.fixture
def conn(client):
    c = db.connect()
    yield c
    c.close()


def in_db(uid=1):
    c = db.connect()
    try:
        return c.execute("SELECT clicks FROM users WHERE uid = ?", (uid,)).fetchone()[0]
    finally:
        c.close()


def zhi(client, frozen, times=1):
    for _ in range(times):
        frozen[0] += config.ZHI_GAP
        r = client.post("/api/zhi", json={"n": 1}).json()
    return r["clicks"]


def test_written_after_idle(client, sent, frozen, now, conn):
    login(client, sent)
    assert zhi(client, frozen, 5) == 5
    now[0] += config.ZHI_IDLE - 1
    assert clicks.flush(conn) == 0 and in_db() == 0
    now[0] += 1
    assert clicks.flush(conn) == 1 and in_db() == 5
    assert clicks._pending == {} and clicks.flush(conn) == 0
    assert zhi(client, frozen) == 6


def test_nonstop_is_written_every_hold(client, sent, frozen, now, conn):
    login(client, sent)
    writes = 0
    for _ in range(config.ZHI_HOLD * 2 // 10 + 2):   # 每 10 秒吱一下，一直不停
        zhi(client, frozen)
        now[0] += 10
        writes += clicks.flush(conn)
    assert writes == 2 and in_db() >= config.ZHI_HOLD * 2 // 10


def test_only_idle_people_are_written(client, sent, frozen, now, conn):
    login(client, sent)
    login(client, sent, "b@example.com")
    clicks.add(1)
    now[0] += config.ZHI_IDLE
    clicks.add(2)
    assert clicks.flush(conn) == 1
    assert (in_db(1), in_db(2)) == (1, 0)


@pytest.mark.parametrize("path,value", [
    ("/api/me", lambda r: r["clicks"]),
    ("/api/checkin/today", lambda r: r["clicks"]),
    ("/api/users/1", lambda r: r["clicks"]),
    ("/api/leaderboard", lambda r: r["by_clicks"][0]["value"]),
    ("/api/leaderboard", lambda r: r["total_clicks"]),
])
def test_reading_sees_memory_without_writing(client, sent, frozen, path, value):
    login(client, sent)
    zhi(client, frozen, 3)
    assert value(client.get(path).json()) == 3
    assert in_db() == 0


def test_rank_and_tier_use_memory(client, sent, frozen, conn):
    login(client, sent)
    login(client, sent, "b@example.com")
    conn.execute("UPDATE users SET clicks = 2 WHERE uid = 1")
    for _ in range(3):
        clicks.add(2)
    r = client.get("/api/leaderboard").json()
    assert [(e["uid"], e["value"], e["uid_tier"]) for e in r["by_clicks"]] == [(2, 3, "gold"), (1, 2, "silver")]


def test_card_uses_memory(client, sent, frozen):
    login(client, sent)
    url = client.post("/api/checkin").json()["card_url"]
    zhi(client, frozen, 2)
    assert client.get(url).status_code == 200
    assert ".c3." in next((config.DATA_DIR / "cards" / "1").glob("*.png")).name
    assert "?c=3" in client.get(url.replace("/card/", "/c/").removesuffix(".png")).text


def test_checkin_and_zhi_add_up(client, sent, frozen):
    login(client, sent)
    zhi(client, frozen, 2)
    assert client.post("/api/checkin").json()["clicks"] == 3
    assert zhi(client, frozen) == 4


def test_shutdown_writes_everything(client, sent, frozen):
    from app.main import app
    with TestClient(app, headers={"X-ZHIWU": "1"}) as c:
        login(c, sent)
        zhi(c, frozen, 3)
        assert in_db() == 0
    assert in_db() == 3


def test_failed_flush_keeps_count(client, sent, frozen):
    login(client, sent)
    zhi(client, frozen, 2)

    class Broken:
        in_transaction = False

        def execute(self, *a):
            raise sqlite3.OperationalError("disk full")
    clicks.flush_safe(Broken(), True)
    assert clicks.pending(1) == 2 and zhi(client, frozen) == 3


def test_anticheat_sees_memory(client, sent, frozen, monkeypatch):
    login(client, sent)
    zhi(client, frozen, 3)
    monkeypatch.setattr(anticheat, "click_limit", lambda conn: 2)
    assert anticheat.check() == [1]


def test_concurrent_add_flush_and_read(client, sent):
    """邊加邊寫邊讀：不會少算、不會算兩次，讀到的也不會倒退。"""
    login(client, sent)

    def work(i):
        c = db.connect()
        seen = 0
        try:
            for _ in range(50):
                clicks.add(1)
                if i % 2:
                    clicks.flush(c, everyone=True)
                n = clicks.total(c, 1)
                assert n >= seen
                seen = n
        finally:
            c.close()
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(work, range(6)))
    c = db.connect()
    clicks.flush(c, everyone=True)
    c.close()
    assert in_db() == 300 and clicks._pending == {}


def test_wal_stays_while_running(client, sent):
    """一直有一條連線開著：請求結束時 SQLite 不會每次都整理 WAL。"""
    login(client, sent)
    assert (config.DATA_DIR / "zhiwu.db-wal").exists()
