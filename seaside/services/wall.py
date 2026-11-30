"""墙：悄悄话墙 / 匿名祝愿 / 匿名感谢 / 失物招领（设计文档 §6）。"""
from __future__ import annotations

import uuid

import aiosqlite

from ..errors import SilentFail
from ..models import Uid, now

KINDS = {"wall": "悄悄话", "wish": "祝愿", "thanks": "感谢", "lost": "失物"}
MAX_LEN = 50


async def post(db: aiosqlite.Connection, uid: Uid, kind: str, content: str) -> None:
    text = (content or "").strip()
    if kind not in KINDS or not text or len(text) > MAX_LEN:
        raise SilentFail()
    await db.execute(
        "INSERT INTO wall(id,uid,kind,content,at) VALUES(?,?,?,?,?)",
        (uuid.uuid4().hex, uid, kind, text, now()))
    await db.commit()


async def recent(db: aiosqlite.Connection, kind: str | None = None, limit: int = 10) -> list[tuple]:
    if kind:
        cur = await db.execute(
            "SELECT kind, content, at FROM wall WHERE kind=? ORDER BY at DESC LIMIT ?",
            (kind, limit))
    else:
        cur = await db.execute(
            "SELECT kind, content, at FROM wall ORDER BY at DESC LIMIT ?", (limit,))
    return list(await cur.fetchall())


async def count(db: aiosqlite.Connection, kind: str | None = None) -> int:
    if kind:
        cur = await db.execute("SELECT COUNT(*) FROM wall WHERE kind=?", (kind,))
    else:
        cur = await db.execute("SELECT COUNT(*) FROM wall")
    return (await cur.fetchone())[0]
