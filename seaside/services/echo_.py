"""回音：待取列表 / 已读 / 按前缀定位（设计文档 §5.1）。"""
from __future__ import annotations

import aiosqlite

from ..config import PARAMS
from ..models import Uid


async def unread(db: aiosqlite.Connection, uid: Uid, limit: int | None = None) -> list[tuple]:
    cur = await db.execute(
        "SELECT id, content, created_at FROM echo WHERE to_uid=? AND read=0 "
        "ORDER BY created_at DESC LIMIT ?", (uid, limit or PARAMS.echo_page))
    return list(await cur.fetchall())


async def mark_read(db: aiosqlite.Connection, ids: list[str]) -> None:
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    await db.execute(f"UPDATE echo SET read=1 WHERE id IN ({marks})", ids)
    await db.commit()


async def find(db: aiosqlite.Connection, prefix: str) -> tuple | None:
    cur = await db.execute(
        "SELECT id, bottle_id, to_uid, content, read FROM echo WHERE id LIKE ?",
        (prefix + "%",))
    return await cur.fetchone()
