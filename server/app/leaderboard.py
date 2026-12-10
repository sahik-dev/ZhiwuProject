"""全服總榜：總簽到次數、總吱吱次數，加上兩個排行榜。

- 不算管理員（UID 0），總數也不算
- 被反作弊標記的帳號照常上榜；管理員清掉作弊者的數字後，下一次讀取就會反映（不快取，每次即時算）
- 數字是 0 的帳號不上榜；同分同名次（1、1、3），同分時 UID 小的排前面
- 登入的人（管理員除外）沒進前 10 名時，另外回傳他自己那一列（me_days / me_clicks），0 次的名次是 null
"""
import sqlite3

from fastapi import APIRouter, Depends

from . import clicks, config
from .db import get_db
from .deps import optional_user
from .titles import badge, fmt_uid, rank_tiers
from .users import avatar_url

router = APIRouter()


def _entry(r: sqlite3.Row, rank: int | None, value: int, tiers: dict[int, str]) -> dict:
    return {
        "rank": rank,
        "uid": r["uid"],
        "uid_str": fmt_uid(r["uid"]),
        "display_name": r["display_name"],
        "avatar_url": avatar_url(r),
        **badge(r, tiers),
        "value": value,
    }


def _entries(rows: list[sqlite3.Row], tiers: dict[int, str]) -> list[dict]:
    out, rank, prev = [], 0, None
    for i, r in enumerate(rows, 1):
        if r["value"] != prev:
            rank, prev = i, r["value"]
        out.append(_entry(r, rank, r["value"], tiers))
    return out


def _me(user: sqlite3.Row | None, top: list[sqlite3.Row], value: int, above: int, tiers: dict[int, str]) -> dict | None:
    """自己那一列；沒登入、是管理員、已經在榜上就是 None。above = 比自己高的人數。"""
    if user is None or user["uid"] == config.ADMIN_UID or any(r["uid"] == user["uid"] for r in top):
        return None
    return _entry(user, above + 1 if value else None, value, tiers)


@router.get("/api/leaderboard")
def leaderboard(me: sqlite3.Row | None = Depends(optional_user), conn: sqlite3.Connection = Depends(get_db)):
    admin, size = config.ADMIN_UID, config.LEADERBOARD_SIZE
    total_checkins = conn.execute("SELECT COUNT(*) FROM checkins WHERE uid != ?", (admin,)).fetchone()[0]
    total_clicks = clicks.query(
        conn, "SELECT COALESCE(SUM(clicks + pending_clicks(uid)), 0) FROM users WHERE uid != ?", (admin,))[0][0]
    by_days = conn.execute(
        "SELECT u.*, COUNT(*) AS value FROM users u JOIN checkins c ON c.uid = u.uid "
        "WHERE u.uid != ? GROUP BY u.uid ORDER BY value DESC, u.uid ASC LIMIT ?", (admin, size)).fetchall()
    by_clicks = clicks.query(
        conn, "SELECT *, clicks + pending_clicks(uid) AS value FROM users WHERE uid != ? AND value > 0 "
        "ORDER BY value DESC, uid ASC LIMIT ?", (admin, size))
    tiers = rank_tiers(conn)
    days = my_clicks = days_above = clicks_above = 0
    if me is not None:
        days = conn.execute("SELECT COUNT(*) FROM checkins WHERE uid = ?", (me["uid"],)).fetchone()[0]
        my_clicks = clicks.total(conn, me["uid"])
        days_above = conn.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM checkins WHERE uid != ? GROUP BY uid HAVING COUNT(*) > ?)",
            (admin, days)).fetchone()[0]
        clicks_above = clicks.query(
            conn, "SELECT COUNT(*) FROM users WHERE uid != ? AND clicks + pending_clicks(uid) > ?",
            (admin, my_clicks))[0][0]
    return {
        "total_checkins": total_checkins,
        "total_clicks": total_clicks,
        "by_days": _entries(by_days, tiers),
        "by_clicks": _entries(by_clicks, tiers),
        "me_days": _me(me, by_days, days, days_above, tiers),
        "me_clicks": _me(me, by_clicks, my_clicks, clicks_above, tiers),
    }
