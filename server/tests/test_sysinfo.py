"""1.4.1：系統資訊、吱吱的 log 改成每分鐘一行。1.4.2：活躍人數、硬碟占用。"""
import logging
import os
import time

import pytest

from app import config, sysinfo

from .conftest import admin_code, admin_verify, login
from .test_zhi import frozen  # noqa: F401


@pytest.fixture
def now(monkeypatch):
    t = [9000.0]
    monkeypatch.setattr(sysinfo, "_now", lambda: t[0])
    monkeypatch.setattr(sysinfo, "_reported", (0, 0, t[0]))
    for name in ("zhi", "rejected", "requests"):
        monkeypatch.setattr(sysinfo, name, 0)
    sysinfo._last.clear()
    sysinfo._samples.clear()
    return t


@pytest.fixture(autouse=True)
def no_disk(monkeypatch):
    monkeypatch.setattr(sysinfo, "_disk", {})
    monkeypatch.setattr(sysinfo, "_disk_at", None)
    monkeypatch.setattr(sysinfo, "_disk_busy", False)


def test_admin_only(client, sent, fake_clock):
    assert client.get("/api/admin/system").status_code == 401
    login(client, sent)
    assert client.get("/api/admin/system").status_code == 403
    client.cookies.clear()
    assert admin_verify(client, admin_code(fake_clock)).status_code == 200
    r = client.get("/api/admin/system").json()
    assert r["version"] and r["uptime"] >= 0 and r["mail"]["limit"] == config.MAIL_DAY_LIMIT
    assert r["players"] == 1                           # 管理員不算
    assert [d["path"] for d in r["disk"]] == ["/data", "/memes"]
    assert "mail" not in client.get("/api/admin/notices").json()


def test_rate_is_per_second(client, sent, fake_clock, frozen, now):
    admin_verify(client, admin_code(fake_clock))
    sysinfo._samples.clear()
    sysinfo.sample()
    for _ in range(3):
        frozen[0] += config.ZHI_GAP
        client.post("/api/zhi", json={"n": 1})
    now[0] += 6
    r = client.get("/api/admin/system").json()
    assert r["rate"]["zhi"] == 0.5 and r["zhi_users"] == 1 and r["zhi_unsaved"] == 3
    assert r["rate"]["requests"] == pytest.approx(4 / 6)   # 3 下吱吱 + 這個請求
    now[0] += 5
    assert client.get("/api/admin/system").json()["zhi_users"] == 0   # 10 秒沒吱


def test_unreadable_is_none(client, sent, fake_clock, monkeypatch, tmp_path):
    monkeypatch.setattr(sysinfo, "_CGROUP", tmp_path / "x")
    monkeypatch.setattr(sysinfo, "_PROC", tmp_path / "y")
    sysinfo._samples.clear()
    admin_verify(client, admin_code(fake_clock))
    r = client.get("/api/admin/system").json()
    assert [r["memory"], r["memory_limit"], r["total"]["rx"], r["total"]["write"]] == [None] * 4
    assert r["cpu_limit"] == os.cpu_count()


def test_reads_linux_files(monkeypatch, tmp_path):
    cg, proc = tmp_path / "cg", tmp_path / "proc"
    for d in (cg, proc / "net", proc / "self"):
        d.mkdir(parents=True)
    (cg / "memory.stat").write_text("anon 1039360000\nfile 286720\n")
    (cg / "memory.max").write_text("max\n")
    (cg / "cpu.max").write_text("200000 100000\n")
    (proc / "self/io").write_text("rchar: 1\nread_bytes: 11218944\nwrite_bytes: 234010828\ncancelled_write_bytes: 5\n")
    (proc / "net/dev").write_text("Inter-| Receive\n face |bytes packets\n"
                                  "    lo: 9 0 0 0 0 0 0 0 9 0 0 0 0 0 0 0\n"
                                  "  eth0: 418 1 0 0 0 0 0 0 766 1 0 0 0 0 0 0\n")
    monkeypatch.setattr(sysinfo, "_CGROUP", cg)
    monkeypatch.setattr(sysinfo, "_PROC", proc)
    assert sysinfo.memory() == (1039360000, None) and sysinfo.cpu_limit() == 2
    c = sysinfo.counters()
    assert (c["read"], c["write"], c["rx"], c["tx"]) == (11218944, 234010828, 418, 766)
    (cg / "memory.max").write_text("2147483648\n")
    (cg / "cpu.max").write_text("max 100000\n")
    assert sysinfo.memory()[1] == 2147483648 and sysinfo.cpu_limit() == os.cpu_count()
    (cg / "memory.max").write_text("max\n")            # 沒設上限：主機的總記憶體
    (proc / "meminfo").write_text("MemTotal:       32000 kB\nMemFree: 5 kB\n")
    assert sysinfo.memory()[1] == 32000 * 1024


def sizes():
    for _ in range(100):
        out = {d["path"]: d["size"] for d in sysinfo.disk()}
        if not sysinfo._disk_busy and None not in out.values():
            return out
        time.sleep(0.02)
    raise AssertionError("硬碟占用一直沒算完")


def test_disk_usage(monkeypatch, tmp_path, now):
    data, memes, hdd = (tmp_path / n for n in ("data", "memes", "hdd"))
    for d in (data / "cards/1", memes, hdd / "1"):
        d.mkdir(parents=True)
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEME_DIR", memes)
    monkeypatch.setattr(config, "CARD_MOUNT", hdd)
    (data / "a").write_bytes(b"x" * 8192)
    (data / "cards/1/b").write_bytes(b"x" * 8192)
    first = sizes()
    assert list(first) == ["/data", "/memes"]          # 沒掛 /card
    assert first["/data"] == 2 * sysinfo._usage(data / "cards") > 0 and first["/memes"] == 0

    (memes / "c").write_bytes(b"x" * 8192)
    now[0] += config.SYS_DISK - 1
    assert sizes() == first                            # 10 分鐘內不重算
    now[0] += 1
    sysinfo.disk()
    assert sizes()["/memes"] == first["/data"] / 2

    monkeypatch.setattr(os.path, "ismount", lambda p: str(p) == str(hdd))
    (hdd / "1/d").write_bytes(b"x" * 8192)
    now[0] += config.SYS_DISK
    assert list(sizes()) == ["/data", "/memes", "/card"] and sizes()["/card"] > 0


def test_missing_folder_is_zero(tmp_path):
    assert sysinfo._usage(tmp_path / "nope") == 0


def access(path, status):
    return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                             ("1.2.3.4:5", "POST", path, "1.1", status), None)


def test_only_zhi_is_left_out_of_access_log():
    show = sysinfo.SkipZhi().filter
    assert not show(access("/api/zhi", 200)) and not show(access("/api/zhi", 429)) and not show(access("/api/zhi?x=1", 200))
    assert show(access("/api/zhi", 500)) and show(access("/api/zhi", 401))
    assert show(access("/healthz", 200)) and show(access("/api/checkin", 200)) and show(access("/api/zhi2", 200))
    assert show(logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "hi", None, None))
    import app.main  # noqa: F401
    assert any(isinstance(f, sysinfo.SkipZhi) for f in logging.getLogger("uvicorn.access").filters)


def test_report_every_minute(client, sent, frozen, now):
    login(client, sent)
    assert sysinfo.report() is None                    # 沒人吱就不印
    for _ in range(6):
        frozen[0] += config.ZHI_GAP
        assert client.post("/api/zhi", json={"n": 1}).json()["added"] == 1
    assert client.post("/api/zhi", json={"n": 1}).json()["added"] == 0   # 太快
    now[0] += 60
    assert sysinfo.report() == "[zhi] last 60s: +6 (0.1/s), 1 users, 1 rejected | since start: 6"
    now[0] += 60
    assert sysinfo.report() is None
    frozen[0] += config.ZHI_GAP
    client.post("/api/zhi", json={"n": 1})
    now[0] += 60
    assert sysinfo.report().endswith("since start: 7")
    now[0] += 120
    sysinfo.report()
    assert sysinfo._last == {}                         # 走了的人不會一直佔記憶體
