"""时间胶囊：写给未来自己，到期后自取（不推送，设计文档 §5.2）。"""
from __future__ import annotations

import uuid

import aiosqlite

from ..errors import SilentFail
from ..models import Uid, now

ALLOWED_DAYS = (3, 7, 30)
MAX_LEN = 50


async def create(db: aiosqlite.Connection, uid: Uid, days: int, content: str) -> float:
    text = (content or "").strip()
    if days not in ALLOWED_DAYS or not text or len(text) > MAX_LEN:
        raise SilentFail()
    due = now() + days * 86400
    await db.execute(
        "INSERT INTO capsule(id,uid,content,due_at,delivered) VALUES(?,?,?,?,0)",
        (uuid.uuid4().hex, uid, text, due))
    await db.commit()
    return due


async def take_due(db: aiosqlite.Connection, uid: Uid) -> list[str]:
    """取出所有到期未读的胶囊，并标记已送达。"""
    t = now()
    cur = await db.execute(
        "SELECT id, content FROM capsule WHERE uid=? AND delivered=0 AND due_at<=?",
        (uid, t))
    rows = list(await cur.fetchall())
    if rows:
        ids = [r[0] for r in rows]
        marks = ",".join("?" * len(ids))
        await db.execute(f"UPDATE capsule SET delivered=1 WHERE id IN ({marks})", ids)
        await db.commit()
    return [r[1] for r in rows]


async def waiting(db: aiosqlite.Connection, uid: Uid) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM capsule WHERE uid=? AND delivered=0", (uid,))
    return (await cur.fetchone())[0]
