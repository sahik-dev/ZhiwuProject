"""UID 的底色與稱號。

- 一般使用者：淺咖啡底
- 管理員（UID 0）預設橘底（網站主色）
- 全服總榜（簽到、吱吱）任一個的前三名：金、銀、銅底，兩榜都有就取比較好的
- 管理員可以幫任何 UID 指定一個顏色和一個稱號（users.title / users.title_color），會蓋過上面的
都只是顯示用，不帶任何權限。顯示的地方：側欄、個人頁、審核頁、小卡。
"""
import re
import sqlite3

from . import clicks, config

# 預設的特殊序號：底色、文字色（網頁的 web/style.css .uid.tier-* 用同樣的顏色）
TIER_COLORS = {
    "default": ((201, 162, 122), (42, 20, 0)),    # 淺咖啡 #C9A27A：所有 UID 的預設底色
    "admin": ((255, 138, 31), (42, 20, 0)),       # 橘 #FF8A1F（style.css 的 --accent）
    "gold": ((255, 211, 77), (42, 20, 0)),        # 金 #FFD34D
    "silver": ((212, 217, 224), (42, 20, 0)),     # 銀 #D4D9E0
    "bronze": ((168, 95, 42), (255, 255, 255)),   # 銅 #A85F2A
}
RANK_TIERS = {1: "gold", 2: "silver", 3: "bronze"}
DEFAULT_TITLE_COLOR = "#ff8a1f"   # 只給稱號沒給顏色時用主色
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_INK, _WHITE = (42, 20, 0), (255, 255, 255)


def fmt_uid(uid: int) -> str:
    return f"{uid:08d}"


def rank_tiers(conn: sqlite3.Connection) -> dict[int, str]:
    """兩個排行榜前三名的 {uid: gold / silver / bronze}。名次和全服總榜一樣：不算管理員和 0 次，同分同名次。"""
    rows = clicks.query(
        conn,
        "SELECT uid, MIN(r) FROM ("
        "  SELECT uid, RANK() OVER (ORDER BY COUNT(*) DESC) AS r FROM checkins WHERE uid != ? GROUP BY uid"
        "  UNION ALL"
        "  SELECT uid, RANK() OVER (ORDER BY clicks + pending_clicks(uid) DESC) AS r FROM users "
        "  WHERE uid != ? AND clicks + pending_clicks(uid) > 0"
        ") WHERE r <= 3 GROUP BY uid", (config.ADMIN_UID, config.ADMIN_UID))
    return {uid: RANK_TIERS[r] for uid, r in rows}


def uid_tier(uid: int, tiers: dict[int, str] | None = None) -> str | None:
    """tiers = rank_tiers(conn)。"""
    return "admin" if uid == config.ADMIN_UID else (tiers or {}).get(uid)


def valid_color(color: str) -> bool:
    return bool(_COLOR_RE.match(color))


def hex_rgb(color: str) -> tuple[int, int, int]:
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def text_on(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    """底色上要用深色字還是白字（依亮度）。前端 web/app.js 的 textOn() 用同一條公式。"""
    r, g, b = rgb
    return _INK if (r * 299 + g * 587 + b * 114) / 1000 >= 150 else _WHITE


def badge(user: sqlite3.Row, tiers: dict[int, str]) -> dict:
    """API 回傳用：uid_tier（預設樣式）、title（稱號）、title_color（指定的顏色，#rrggbb 或 None）。"""
    return {
        "uid_tier": uid_tier(user["uid"], tiers),
        "title": user["title"],
        "title_color": user["title_color"] or None,
    }


def badge_colors(user: sqlite3.Row, tiers: dict[int, str] | None = None) -> tuple[tuple, tuple]:
    """小卡用：(底色, 文字色)。管理員指定的顏色 > 管理員橘 / 前三名金銀銅 > 一般使用者淺咖啡。"""
    if user["title_color"]:
        bg = hex_rgb(user["title_color"])
        return bg, text_on(bg)
    return TIER_COLORS[uid_tier(user["uid"], tiers) or "default"]
