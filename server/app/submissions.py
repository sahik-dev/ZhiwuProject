"""使用者投稿迷因圖，管理員審核。

流程：使用者上傳 → 重新編碼後存在 DATA_DIR/submissions/<id>.<ext>（pending）
      → 管理員同意：依 image/ 的命名規則存成 MEME_DIR/zhiwu_<下一號>.<ext>（memes.store_meme），之後的小卡就可能抽到
      → 管理員拒絕：刪掉檔案，紀錄保留（每日額度要算）
本人可以：取消審核中的（額度還回去）、刪除未通過的紀錄（額度不還）、申請下架已加入的（管理員同意才下架）
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import clock, config, images, limits
from .memes import MEDIA_TYPES, clean_source, gallery_urls, process_meme, set_meme, store_meme, write_atomic
from .db import get_db, transaction
from .deps import admin_user, current_user, fail
from .titles import badge, fmt_uid, rank_tiers

router = APIRouter()

SELECT = "SELECT s.*, m.hidden_at AS meme_hidden FROM submissions s LEFT JOIN memes m ON m.name = s.meme "
# 等管理員處理的：待審投稿、申請下架
QUEUE = "(s.status = 'pending' OR (s.status = 'approved' AND s.takedown = 'pending' AND m.hidden_at IS NULL))"


def submission_dir() -> Path:
    return config.DATA_DIR / "submissions"


def pending_path(row: sqlite3.Row) -> Path:
    return submission_dir() / f"{row['id']}.{row['ext']}"


def iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def image_url(row: sqlite3.Row) -> str | None:
    return None if row["status"] in ("rejected", "deleted") else f"/api/submissions/{row['id']}/image"


def used_today(conn: sqlite3.Connection, uid: int, day: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM submissions WHERE uid = ? AND day = ?", (uid, day)).fetchone()[0]


def quota(conn: sqlite3.Connection, uid: int) -> dict:
    used = used_today(conn, uid, clock.today())
    return {"used": used, "limit": config.SUBMIT_PER_DAY, "remaining": max(0, config.SUBMIT_PER_DAY - used)}


def get(conn: sqlite3.Connection, sid: int) -> sqlite3.Row | None:
    return conn.execute(SELECT + "WHERE s.id = ?", (sid,)).fetchone()


def state(row: sqlite3.Row) -> str:
    """給畫面用的狀態：pending / rejected / approved / takedown（申請下架中）/ denied（不同意下架）/ hidden（已下架）"""
    if row["status"] != "approved":
        return row["status"]
    if row["meme_hidden"]:
        return "hidden"
    return {"pending": "takedown", "denied": "denied"}.get(row["takedown"], "approved")


def item(row: sqlite3.Row) -> dict:
    url = image_url(row)
    shown = row["status"] == "approved" and row["meme"] and not row["meme_hidden"]
    return {"id": row["id"], "status": row["status"], "state": state(row), "created_at": iso(row["created_at"]),
            "image_url": url, "thumb_url": gallery_urls(row["meme"])["thumb_url"] if shown else url,
            "source": row["source"]}


def pending_count(conn: sqlite3.Connection) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM ({SELECT} WHERE {QUEUE})").fetchone()[0]


# ---------- 使用者 ----------

_upload_hits = limits.Window("SUBMIT_LIMIT", "UPLOAD_WINDOW")


@router.post("/api/submissions")
def upload(file: UploadFile = File(...), source: str = Form(""), user=Depends(current_user),
           conn: sqlite3.Connection = Depends(get_db)):
    source = clean_source(source)
    if not _upload_hits.allow(user["uid"]):
        fail(429, "too_frequent")
    data = file.file.read(config.SUBMIT_MAX_BYTES + 1)
    if len(data) > config.SUBMIT_MAX_BYTES:
        fail(413, "file_too_large")
    with images.slot():
        body, ext = process_meme(data)  # 先處理圖片，不佔用寫入鎖
    day = clock.today()
    submission_dir().mkdir(parents=True, exist_ok=True)
    # BEGIN IMMEDIATE：同時上傳好幾張也不會超過額度；寫檔失敗會連同 INSERT 一起還原
    with transaction(conn):
        if used_today(conn, user["uid"], day) >= config.SUBMIT_PER_DAY:
            fail(429, "quota_exceeded")
        cur = conn.execute("INSERT INTO submissions(uid, day, ext, source, created_at) VALUES (?, ?, ?, ?, ?)",
                           (user["uid"], day, ext, source, clock.ts()))
        row = get(conn, cur.lastrowid)
        write_atomic(pending_path(row), body)
    return {"item": item(row), **quota(conn, user["uid"])}


@router.get("/api/submissions")
def my_submissions(user=Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    rows = conn.execute(SELECT + "WHERE s.uid = ? AND s.status != 'deleted' ORDER BY s.id DESC LIMIT 200", (user["uid"],))
    return {**quota(conn, user["uid"]), "items": [item(r) for r in rows]}


def _mine(conn: sqlite3.Connection, sid: int, user: sqlite3.Row) -> sqlite3.Row:
    row = get(conn, sid)
    if row is None or row["uid"] != user["uid"] or row["status"] == "deleted":
        fail(404, "not_found")
    return row


@router.delete("/api/submissions/{sid}")
def remove(sid: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """審核中：取消投稿，額度還回去。未通過：刪除紀錄，額度不還。"""
    with transaction(conn):
        row = _mine(conn, sid, user)
        if row["status"] == "pending":
            conn.execute("DELETE FROM submissions WHERE id = ?", (sid,))
        elif row["status"] == "rejected":
            conn.execute("UPDATE submissions SET status = 'deleted' WHERE id = ?", (sid,))
        else:
            fail(409, "already_reviewed")
    pending_path(row).unlink(missing_ok=True)
    return quota(conn, user["uid"])


@router.post("/api/submissions/{sid}/takedown")
def ask_takedown(sid: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    """申請下架已加入的圖；管理員不同意過就不能再申請。"""
    with transaction(conn):
        if state(_mine(conn, sid, user)) != "approved":
            fail(409, "already_reviewed")
        conn.execute("UPDATE submissions SET takedown = 'pending' WHERE id = ?", (sid,))
    return item(get(conn, sid))


@router.get("/api/submissions/{sid}/image")
def submission_image(sid: int, user=Depends(current_user), conn: sqlite3.Connection = Depends(get_db)):
    row = conn.execute("SELECT * FROM submissions WHERE id = ?", (sid,)).fetchone()
    # 只有上傳者本人和管理員看得到；別人一律當作不存在
    if row is None or (row["uid"] != user["uid"] and user["uid"] != config.ADMIN_UID):
        fail(404, "not_found")
    if row["status"] == "pending":
        path = pending_path(row)
    elif row["status"] == "approved" and row["meme"]:
        path = config.MEME_DIR / row["meme"]
    else:
        fail(404, "not_found")
    if not path.is_file():
        fail(404, "not_found")
    ext = path.suffix.lower().lstrip(".")
    return FileResponse(path, media_type=MEDIA_TYPES.get(ext, "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=3600"})


# ---------- 管理員審核 ----------

@router.get("/api/admin/submissions")
def next_pending(admin=Depends(admin_user), conn: sqlite3.Connection = Depends(get_db)):
    """最舊的一張待審投稿或下架申請（一張一張審）。"""
    row = conn.execute(
        "SELECT s.*, m.hidden_at AS meme_hidden, u.display_name, u.title, u.title_color FROM submissions s "
        f"JOIN users u ON u.uid = s.uid LEFT JOIN memes m ON m.name = s.meme WHERE {QUEUE} ORDER BY s.id LIMIT 1").fetchone()
    left = pending_count(conn)
    if row is None:
        return {"item": None, "pending": left}
    return {
        "item": {
            **item(row),
            "kind": "upload" if row["status"] == "pending" else "takedown",
            "uploader": {"uid": row["uid"], "uid_str": fmt_uid(row["uid"]), **badge(row, rank_tiers(conn)),
                         "display_name": row["display_name"]},
        },
        "pending": left,
    }


def _load_pending(conn: sqlite3.Connection, sid: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM submissions WHERE id = ?", (sid,)).fetchone()
    if row is None:
        fail(404, "not_found")
    if row["status"] != "pending":
        fail(409, "already_reviewed")
    return row


class ApproveIn(BaseModel):
    source: str | None = None   # 沒給 = 用投稿者填的


@router.post("/api/admin/submissions/{sid}/approve")
def approve(sid: int, body: ApproveIn | None = None, admin=Depends(admin_user),
            conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):  # 寫入鎖確保兩次同意不會拿到同一個編號
        row = _load_pending(conn, sid)
        src = pending_path(row)
        if not src.is_file():
            fail(404, "not_found")
        source = clean_source(row["source"] if body is None or body.source is None else body.source)
        name = store_meme(conn, src.read_bytes(), row["ext"], source)
        conn.execute("UPDATE submissions SET status = 'approved', meme = ?, source = ?, reviewed_at = ? WHERE id = ?",
                     (name, source, clock.ts(), sid))
    src.unlink(missing_ok=True)
    print(f"[review] approved #{sid} from UID {fmt_uid(row['uid'])} -> {name}", flush=True)
    return {"id": sid, "status": "approved", "meme": name, "pending": pending_count(conn)}


@router.post("/api/admin/submissions/{sid}/reject")
def reject(sid: int, admin=Depends(admin_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        row = _load_pending(conn, sid)
        conn.execute("UPDATE submissions SET status = 'rejected', reviewed_at = ? WHERE id = ?", (clock.ts(), sid))
    pending_path(row).unlink(missing_ok=True)
    print(f"[review] rejected #{sid} from UID {fmt_uid(row['uid'])}", flush=True)
    return {"id": sid, "status": "rejected", "pending": pending_count(conn)}


class TakedownIn(BaseModel):
    approve: bool


@router.post("/api/admin/submissions/{sid}/takedown")
def review_takedown(sid: int, body: TakedownIn, admin=Depends(admin_user), conn: sqlite3.Connection = Depends(get_db)):
    with transaction(conn):
        row = get(conn, sid)
        if row is None:
            fail(404, "not_found")
        if state(row) != "takedown":
            fail(409, "already_reviewed")
        conn.execute("UPDATE submissions SET takedown = ? WHERE id = ?", ("" if body.approve else "denied", sid))
        if body.approve:
            set_meme(conn, row["meme"], hidden=True)
    print(f"[review] takedown {'approved' if body.approve else 'denied'} #{sid} {row['meme']}", flush=True)
    return {"id": sid, "state": state(get(conn, sid)), "pending": pending_count(conn)}
