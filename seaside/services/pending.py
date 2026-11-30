"""待输入状态：点了按钮之后，下一条普通消息就是答案。

设计意图（设计文档 §7「按钮优先」）：用户点「投瓶」，机器人问一句，
用户直接打字，不用记 /投瓶 这种指令格式。
"""
from __future__ import annotations

import aiosqlite

from ..models import now

TTL = 300          # 5 分钟内有效，超时当没点过


async def set_pending(db: aiosqlite.Connection, key: str, action: str, params: str = "") -> None:
    await db.execute(
        "INSERT INTO pending_input(key,action,params,at) VALUES(?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET action=excluded.action, "
        "params=excluded.params, at=excluded.at",
        (key, action, params, now()))
    await db.commit()


async def get_pending(db: aiosqlite.Connection, key: str) -> tuple[str, str] | None:
    cur = await db.execute(
        "SELECT action, params, at FROM pending_input WHERE key=?", (key,))
    row = await cur.fetchone()
    if not row:
        return None
    if now() - row[2] > TTL:
        await clear_pending(db, key)
        return None
    return row[0], row[1]


async def clear_pending(db: aiosqlite.Connection, key: str) -> None:
    await db.execute("DELETE FROM pending_input WHERE key=?", (key,))
    await db.commit()
