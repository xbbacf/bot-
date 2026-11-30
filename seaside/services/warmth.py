"""余温：解除牵绊后留下的记录（只增不删，本人可翻）。"""
from __future__ import annotations

import aiosqlite

from ..models import Uid


async def list_warmth(db: aiosqlite.Connection, uid: Uid, limit: int = 10) -> list[tuple]:
    cur = await db.execute(
        "SELECT detail, at FROM older WHERE uid=? AND kind='warmth' "
        "ORDER BY at DESC LIMIT ?", (uid, limit))
    return list(await cur.fetchall())


async def count_warmth(db: aiosqlite.Connection, uid: Uid) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM older WHERE uid=? AND kind='warmth'", (uid,))
    row = await cur.fetchone()
    return row[0] if row else 0
