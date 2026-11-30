"""漂流瓶：投 / 捞 / 回一句 / 放回（设计文档 §5.1）。

自取机制：回音进对方待取队列，不主动推送。
"""
from __future__ import annotations

import random
import uuid

import aiosqlite

from ..config import PARAMS
from ..errors import SilentFail
from ..models import Uid, now
from ..ratelimit import check_and_bump


async def cast(db: aiosqlite.Connection, author: Uid, content: str) -> None:
    text = (content or "").strip()
    if not text or len(text) > PARAMS.max_len:
        raise SilentFail()
    await check_and_bump(db, author, "bottle_cast", PARAMS.cast_daily)
    await db.execute(
        "INSERT INTO bottle(id,author,content,created_at) VALUES(?,?,?,?)",
        (uuid.uuid4().hex, author, text, now()))
    await db.commit()


async def pick(db: aiosqlite.Connection, me: Uid) -> dict | None:
    """捞一个非本人、未上墙的瓶子；极低概率「旧句重逢」捞到自己的旧话。"""
    await check_and_bump(db, me, "bottle_pick", PARAMS.pick_daily)

    # 旧句重逢（设计文档 §5.2）：小概率捞回自己很久以前写的那句
    if random.random() < 0.05:
        cur = await db.execute(
            "SELECT id, content FROM bottle WHERE author=? ORDER BY RANDOM() LIMIT 1", (me,))
        row = await cur.fetchone()
        if row:
            return {"id": row[0], "content": row[1], "reunion": True}
    cur = await db.execute(
        "SELECT id, content FROM bottle WHERE walled=0 AND author<>? "
        "ORDER BY RANDOM() LIMIT 1", (me,))
    row = await cur.fetchone()
    if not row:
        return None
    await db.execute("UPDATE bottle SET picked=picked+1 WHERE id=?", (row[0],))
    await db.execute(
        "INSERT INTO pending_pick(uid,bottle_id,at) VALUES(?,?,?) "
        "ON CONFLICT(uid) DO UPDATE SET bottle_id=excluded.bottle_id, at=excluded.at",
        (me, row[0], now()))
    await db.commit()
    return {"id": row[0], "content": row[1]}


async def current_pick(db: aiosqlite.Connection, me: Uid) -> str | None:
    cur = await db.execute("SELECT bottle_id FROM pending_pick WHERE uid=?", (me,))
    row = await cur.fetchone()
    return row[0] if row else None


async def clear_pick(db: aiosqlite.Connection, me: Uid) -> None:
    await db.execute("DELETE FROM pending_pick WHERE uid=?", (me,))
    await db.commit()


async def reply(db: aiosqlite.Connection, me: Uid, bottle_id: str, content: str) -> str:
    text = (content or "").strip()
    if not text or len(text) > PARAMS.max_len:
        raise SilentFail()
    await check_and_bump(db, me, "bottle_reply", PARAMS.reply_daily)
    cur = await db.execute(
        "SELECT author FROM bottle WHERE id=?", (bottle_id,))
    row = await cur.fetchone()
    if not row or row[0] == me:
        raise SilentFail()
    eid = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO echo(id,bottle_id,to_uid,content,read,created_at) VALUES(?,?,?,?,0,?)",
        (eid, bottle_id, row[0], text, now()))
    await db.execute("UPDATE bottle SET replied=1 WHERE id=?", (bottle_id,))
    await db.execute("DELETE FROM pending_pick WHERE uid=?", (me,))
    await db.commit()
    return eid


async def put_back(db: aiosqlite.Connection, me: Uid, bottle_id: str) -> None:
    await db.execute(
        "UPDATE bottle SET picked=max(picked-1,0) WHERE id=?", (bottle_id,))
    await db.execute("DELETE FROM pending_pick WHERE uid=?", (me,))
    await db.commit()


async def random_from_pool(db: aiosqlite.Connection, limit: int = 1) -> list[str]:
    cur = await db.execute(
        "SELECT content FROM bottle WHERE walled=0 ORDER BY RANDOM() LIMIT ?", (limit,))
    return [r[0] for r in await cur.fetchall()]
