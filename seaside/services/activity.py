"""群活跃度：全量群消息只做计数，不回复、不打扰。

用途：/海况 显示今天群里说了几句话（设计文档 §6 海况「只影响呈现概率」）。
"""
from __future__ import annotations

import aiosqlite

from ..models import today


async def bump(db: aiosqlite.Connection, group_id: str) -> None:
    await db.execute(
        "INSERT INTO group_activity(group_id,day,n) VALUES(?,?,1) "
        "ON CONFLICT(group_id,day) DO UPDATE SET n=n+1",
        (group_id, today()))
    await db.commit()


async def today_count(db: aiosqlite.Connection, group_id: str) -> int:
    cur = await db.execute(
        "SELECT n FROM group_activity WHERE group_id=? AND day=?", (group_id, today()))
    row = await cur.fetchone()
    return row[0] if row else 0
