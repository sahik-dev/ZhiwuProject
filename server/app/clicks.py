"""吱吱次數：正在吱的人先記在記憶體，停下來才寫回資料庫，不用每吱一下就寫一次 SSD。

- 停了 ZHI_IDLE 秒沒吱就寫回去；一直沒停的，每 ZHI_HOLD 秒也會寫一次（當機或斷電最多少算這麼多）
- 正常關機會全部寫完才結束
- 讀次數不會觸發寫入，而是資料庫的加上記憶體裡的：單一個人用 total()；
  SQL 用 pending_clicks(uid)（db.connect 註冊的），而且要透過 query() 執行
- 這裡的函式會等 _lock，不要在交易裡呼叫
"""
import asyncio
import sqlite3
import threading
import time

from . import config

_now = time.monotonic      # 測試會換掉
_lock = threading.Lock()   # 讀寫都要拿：不會看到已經寫進資料庫、但還沒從記憶體拿掉（算兩次）的中間狀態
_pending: dict[int, list] = {}   # uid -> [還沒寫回去的次數, 第一下的時間, 最後一下的時間]


def pending(uid: int) -> int:
    entry = _pending.get(uid)
    return entry[0] if entry else 0


def unsaved() -> int:
    """全部人還沒寫回去的次數。"""
    with _lock:
        return sum(n for n, _, _ in _pending.values())


def query(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    with _lock:
        return conn.execute(sql, args).fetchall()


def total(conn: sqlite3.Connection, uid: int) -> int:
    """某個人的總次數。"""
    rows = query(conn, "SELECT clicks + pending_clicks(uid) FROM users WHERE uid = ?", (uid,))
    return rows[0][0] if rows else 0


def add(uid: int) -> None:
    """加一下。"""
    with _lock:
        now = _now()
        entry = _pending.setdefault(uid, [0, now, now])
        entry[0] += 1
        entry[2] = now


def flush(conn: sqlite3.Connection, everyone: bool = False) -> int:
    """把該寫的寫回資料庫，回傳寫了幾個人。寫失敗的話次數留在記憶體，下次再寫。"""
    with _lock:
        now = _now()
        due = [uid for uid, (_, first, last) in _pending.items()
               if everyone or now - last >= config.ZHI_IDLE or now - first >= config.ZHI_HOLD]
        if not due:
            return 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany("UPDATE users SET clicks = clicks + ? WHERE uid = ?", [(_pending[u][0], u) for u in due])
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        for uid in due:
            del _pending[uid]
        return len(due)


def flush_safe(conn: sqlite3.Connection, everyone: bool = False) -> None:
    try:
        flush(conn, everyone)
    except Exception as e:
        print(f"[clicks] flush failed, will retry: {type(e).__name__}: {e}", flush=True)


async def loop(conn: sqlite3.Connection) -> None:
    while True:
        await asyncio.sleep(config.ZHI_FLUSH)
        await asyncio.to_thread(flush_safe, conn)
