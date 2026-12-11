"""系統資訊（管理員的通知匣上方）和吱吱的 log。

- 數字都是這次開機以來的累計，放記憶體；每 SYS_SAMPLE 秒記一次，和大約 1 分鐘前的相減就是每秒的量
- /api/zhi 太多了，不一筆一筆印 log（SkipZhi），改成每 ZHI_LOG 秒印一行總數
"""
import asyncio
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import APIRouter, Depends

from . import __version__, clicks, config, mailquota
from .db import db_path, get_db
from .deps import admin_user

router = APIRouter()

_now = time.monotonic   # 測試會換掉
_started = time.monotonic()
_CGROUP = Path("/sys/fs/cgroup")
_PROC = Path("/proc")

_lock = threading.Lock()         # 吱吱的計數在 threadpool 裡跑
requests = 0                     # main.py 的 middleware 每個請求加 1
zhi = rejected = 0               # 算到的、太快被擋的吱吱
_last: dict[int, float] = {}     # uid -> 上一次吱的時間
_reported = (0, 0, _started)     # 上次印 log 時的 (zhi, rejected, 時間)
_samples: deque = deque(maxlen=max(1, 60 // config.SYS_SAMPLE))


# ---------- 吱吱 ----------

def count_zhi(uid: int, ok: bool) -> None:
    global zhi, rejected
    with _lock:
        if ok:
            zhi += 1
            _last[uid] = _now()
        else:
            rejected += 1


def active(seconds: float) -> int:
    """最近幾秒內有吱的人數。"""
    since = _now() - seconds
    with _lock:
        return sum(t >= since for t in _last.values())


def report() -> str | None:
    """上次到現在的吱吱總數，印一行 log；沒人吱就不印。"""
    global _reported
    now = _now()
    with _lock:
        added, blocked, secs = zhi - _reported[0], rejected - _reported[1], max(1, now - _reported[2])
        _reported = (zhi, rejected, now)
        users = sum(t >= now - secs for t in _last.values())
        for uid in [u for u, t in _last.items() if t < now - config.ZHI_LOG]:
            del _last[uid]
    if not added and not blocked:
        return None
    line = (f"[zhi] last {secs:.0f}s: +{added} ({added / secs:.1f}/s), {users} users, {blocked} rejected"
            f" | since start: {zhi}")
    print(line, flush=True)
    return line


class SkipZhi(logging.Filter):
    """uvicorn 的 access log：吱吱的 200 和 429 不印，其他的（包括吱吱的其他錯誤）照印。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            _, _, path, _, status = record.args
            return not (path.split("?")[0] == "/api/zhi" and int(status) in (200, 429))
        except (TypeError, ValueError, AttributeError):
            return True


# ---------- 讀系統的數字。讀不到（例如不是 Linux）就是 None ----------

def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _field(path: Path, name: str) -> int | None:
    """找「name 數字」或「name: 數字」那一行。"""
    for line in _read(path).splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[0] == name and parts[1].isdigit():
            return int(parts[1])
    return None


def _net() -> tuple[int | None, int | None]:
    """除了 lo 以外的網路卡合計 (收, 送)。"""
    rows = [line.partition(":") for line in _read(_PROC / "net/dev").splitlines() if ":" in line]
    cols = [rest.split() for name, _, rest in rows if name.strip() != "lo"]
    if not cols:
        return None, None
    return sum(int(c[0]) for c in cols), sum(int(c[8]) for c in cols)


def memory() -> tuple[int | None, int | None]:
    """(程式佔用, 上限)。不含檔案快取；沒設上限是 None。"""
    used = _field(_CGROUP / "memory.stat", "anon")
    if used is None and (kb := _field(_PROC / "self/status", "RssAnon")) is not None:
        used = kb * 1024
    limit = _read(_CGROUP / "memory.max").strip()
    return used, int(limit) if limit.isdigit() else None


def cpu_limit() -> float | None:
    """最多能用幾顆核心。"""
    parts = _read(_CGROUP / "cpu.max").split()
    return int(parts[0]) / int(parts[1]) if len(parts) == 2 and parts[0].isdigit() else None


def counters() -> dict:
    io = _PROC / "self/io"   # 不用 cgroup 的 io.stat：TrueNAS 的 ZFS 不會算進去
    rx, tx = _net()
    return {"at": _now(), "zhi": zhi, "requests": requests, "cpu": time.process_time(),
            "read": _field(io, "read_bytes"), "write": _field(io, "write_bytes"), "rx": rx, "tx": tx}


def sample() -> None:
    _samples.append(counters())


def rates(old: dict, new: dict) -> dict:
    secs = new["at"] - old["at"]
    return {k: None if new[k] is None or old[k] is None or secs <= 0 else max(0, (new[k] - old[k]) / secs)
            for k in new if k != "at"}


def _free(path: Path) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


@router.get("/api/admin/system")
def system(admin=Depends(admin_user), conn: sqlite3.Connection = Depends(get_db)):
    now = counters()
    used, limit = memory()
    cards = config.card_dir()
    db = db_path()
    return {
        "version": __version__,
        "uptime": int(time.monotonic() - _started),
        "rate": rates(_samples[0] if _samples else now, now),
        "total": {k: now[k] for k in ("read", "write", "rx", "tx")},
        "zhi_users": active(10),
        "zhi_unsaved": clicks.unsaved(),
        "cpu_limit": cpu_limit(),
        "memory": used,
        "memory_limit": limit,
        "free_data": _free(config.DATA_DIR),
        "free_card": _free(cards) if cards == config.CARD_MOUNT else None,   # 小卡另外放的話
        "db_size": _size(db) + _size(db.with_name(db.name + "-wal")),
        "mail": mailquota.status(conn),
    }


async def loop() -> None:
    sample()
    due = _now() + config.ZHI_LOG
    while True:
        await asyncio.sleep(config.SYS_SAMPLE)
        sample()
        if _now() >= due:
            due += config.ZHI_LOG
            report()
