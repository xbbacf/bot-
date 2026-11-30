"""见过的人：往来面板的候选人 + 同频判定（设计文档 §4 同频）。"""
from __future__ import annotations

import aiosqlite

from ..models import Uid, now

SAME_TIME_WINDOW = 1800   # 30 分钟内算「同一时刻出现」


async def touch(db: aiosqlite.Connection, scope: str, uid: Uid) -> None:
    await db.execute(
        "INSERT INTO meet(scope,uid,at) VALUES(?,?,?) "
        "ON CONFLICT(scope,uid) DO UPDATE SET at=excluded.at",
        (scope, uid, now()))
    await db.commit()


async def recent(
    db: aiosqlite.Connection, scope: str, exclude: Uid, limit: int = 4
) -> list[str]:
    cur = await db.execute(
        "SELECT uid FROM meet WHERE scope=? AND uid<>? ORDER BY at DESC LIMIT ?",
        (scope, exclude, limit))
    return [r[0] for r in await cur.fetchall()]


async def same_time_count(db: aiosqlite.Connection, scope: str) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM meet WHERE scope=? AND at>=?",
        (scope, now() - SAME_TIME_WINDOW))
    return (await cur.fetchone())[0]
