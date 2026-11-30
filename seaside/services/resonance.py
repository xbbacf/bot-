"""回响：在没预警的时刻，翻出一段旧往来（设计文档 §4）。

不做「删不掉的黑历史」那套恐吓，只做「你自己看得见的旧事」。
"""
from __future__ import annotations

import random

import aiosqlite

from ..models import Uid, now


async def recall(db: aiosqlite.Connection, uid: Uid) -> str | None:
    cur = await db.execute(
        "SELECT detail FROM older WHERE uid=? AND kind IN ('event','warmth') "
        "ORDER BY RANDOM() LIMIT 1", (uid,))
    row = await cur.fetchone()
    return row[0] if row else None


async def maybe_recall(db: aiosqlite.Connection, uid: Uid, chance: float = 0.15) -> str | None:
    """低概率在面板里翻出一条，制造「无预警」的偶然感。"""
    if random.random() > chance:
        return None
    return await recall(db, uid)


async def count(db: aiosqlite.Connection, uid: Uid) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM older WHERE uid=? AND kind IN ('event','warmth')", (uid,))
    return (await cur.fetchone())[0]


async def older_list(db: aiosqlite.Connection, uid: Uid, limit: int = 10) -> list[str]:
    """旧事：只给本人看的记录（设计文档 §3.6）。"""
    cur = await db.execute(
        "SELECT detail FROM older WHERE uid=? AND kind IN ('event','warmth') "
        "ORDER BY at DESC LIMIT ?", (uid, limit))
    return [r[0] for r in await cur.fetchall()]


async def compose_older(db: aiosqlite.Connection, uid: Uid) -> str | None:
    """攒够 5 条回响，合成一段旧事（设计文档 §4 回响）。"""
    cur = await db.execute(
        "SELECT COUNT(*) FROM older WHERE uid=? AND kind IN ('event','warmth')", (uid,))
    n = (await cur.fetchone())[0]
    if n < 5:
        return None
    await db.execute(
        "INSERT INTO older(uid,kind,detail,at) VALUES(?,'past',?,?)",
        (uid, f"一段攒了 {n} 条回响的旧事", now()))
    await db.commit()
    return f"你把 {n} 条散落的回响，收成了一段旧事。"
