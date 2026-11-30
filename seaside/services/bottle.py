"""漂流瓶：投 / 捞 / 回一句 / 放回 / 接力 / 海葬（设计文档 v2 §4）。

空间维度：近海（本群，可相识）/ 远海（公共池，强匿名）；浅滩（易捞）/ 深海（要主动潜）。
时间维度：投出的瓶等下一场潮（0 点 / 12 点）才入海，这是氛围，不是惩罚。
自取机制：回音进对方待取队列，不主动推送。
"""
from __future__ import annotations

import random
import time
import uuid

import aiosqlite

from .. import config as C
from ..config import PARAMS
from ..errors import SilentFail
from ..models import Uid, now
from ..ratelimit import check_and_bump

REEF_RATE = 0.03          # 暗礁：极小概率定向搁浅给某个人
REUNION_RATE = 0.05       # 旧句重逢


def _depth(text: str) -> str:
    """字写满或带情绪词，就是深海；深海要主动「潜」。"""
    if len(text) >= 30 or any(w in text for w in C.DEEP_WORDS):
        return "deep"
    return "shallow"


async def cast(
    db: aiosqlite.Connection, author: Uid, content: str, *,
    space: str = "near", blind: bool = False, group_id: str = "",
    seal_hours: int = 0,
) -> dict:
    """投一个瓶。返回投瓶结果，给回复文案用。"""
    text = (content or "").strip()
    if not text or len(text) > PARAMS.max_len:
        raise SilentFail()
    await check_and_bump(db, author, "bottle_cast", PARAMS.cast_daily)

    if blind:                                  # 盲盒瓶：连自己也不知道去哪片海
        space = random.choice(("near", "far"))
    if space not in ("near", "far"):
        space = "near"
    depth = _depth(text)

    # 暗礁：3% 概率定向搁浅给最近遇见过的人
    reef_to = ""
    if random.random() < REEF_RATE:
        cur = await db.execute(
            "SELECT uid FROM meet WHERE scope=? AND uid<>? ORDER BY at DESC LIMIT 5",
            (f"group:{group_id}" if group_id else "c2c", author))
        people = [r[0] for r in await cur.fetchall()]
        if people:
            reef_to = random.choice(people)

    ts = now()
    released = ts
    status = "floating"
    if seal_hours:                            # 封瓶
        status, released = "sealed", ts + seal_hours * 3600
    elif space == "far":                      # 远海：等下一场潮才漂出去
        from ..engine import next_tide
        status, released = "waiting", next_tide(ts)
    bid = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO bottle(id,author,content,created_at,picked,replied,walled,"
        "space,depth,blind,status,released_at,sealed_until,sealed_to,reef_to,group_id) "
        "VALUES(?,?,?,?,0,0,0,?,?,?,?,?,?,?,?,?)",
        (bid, author, text, ts, space, depth, 1 if blind else 0, status,
         released, 0, "", reef_to, group_id))
    await db.commit()
    return {"id": bid, "space": space, "depth": depth, "blind": blind,
            "reef": bool(reef_to), "released_at": released}


async def cast_sealed(
    db: aiosqlite.Connection, author: Uid, content: str, until: float, to: str = ""
) -> str:
    """封瓶：到 until 才开；to 留空 = 给未来的自己。"""
    text = (content or "").strip()
    if not text or len(text) > PARAMS.max_len:
        raise SilentFail()
    await check_and_bump(db, author, "bottle_cast", PARAMS.cast_daily)
    bid = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO bottle(id,author,content,created_at,sealed_until,sealed_to,status) "
        "VALUES(?,?,?,?,?,?,'sealed')",
        (bid, author, text, now(), until, to))
    await db.commit()
    return bid


async def pick(db: aiosqlite.Connection, me: Uid, group_id: str = "",
               deep: bool = False) -> dict | None:
    """捞一个瓶：暗礁优先 → 本群近海 → 远海；深海要主动潜。"""
    await check_and_bump(db, me, "bottle_pick", PARAMS.pick_daily)

    # 旧句重逢：小概率捞回自己很久以前写的那句
    if random.random() < REUNION_RATE:
        cur = await db.execute(
            "SELECT id, content FROM bottle WHERE author=? AND walled=0 "
            "AND status='floating' ORDER BY RANDOM() LIMIT 1", (me,))
        row = await cur.fetchone()
        if row:
            return {"id": row[0], "content": row[1], "reunion": True, "chain": 0}

    # 暗礁：有人特意搁浅给你的
    cur = await db.execute(
        "SELECT id,content,chain FROM bottle WHERE reef_to=? AND status='floating' "
        "AND walled=0 ORDER BY RANDOM() LIMIT 1", (me,))
    row = await cur.fetchone()
    if row:
        await _mark_picked(db, me, row[0])
        return {"id": row[0], "content": row[1], "reef": True, "chain": row[2] or 0}

    pool_sql = (
        "SELECT id,content,chain FROM bottle WHERE status='floating' AND walled=0 "
        "AND author<>? AND depth=? AND ("
        "(space='near' AND group_id=?) OR space='far') "
        "ORDER BY RANDOM() LIMIT 1")
    depth = "deep" if deep else "shallow"
    cur = await db.execute(pool_sql, (me, depth, group_id))
    row = await cur.fetchone()
    if not row and not deep:
        cur = await db.execute(pool_sql, (me, "deep", group_id))   # 浅滩空了，摸到深海
        row = await cur.fetchone()
    if not row:
        return None
    await _mark_picked(db, me, row[0])
    return {"id": row[0], "content": row[1], "chain": row[2] or 0}


async def _mark_picked(db: aiosqlite.Connection, me: Uid, bid: str) -> None:
    await db.execute("UPDATE bottle SET picked=picked+1 WHERE id=?", (bid,))
    await db.execute(
        "INSERT INTO pending_pick(uid,bottle_id,at) VALUES(?,?,?) "
        "ON CONFLICT(uid) DO UPDATE SET bottle_id=excluded.bottle_id, at=excluded.at",
        (me, bid, now()))
    await db.commit()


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
    cur = await db.execute("SELECT author FROM bottle WHERE id=?", (bottle_id,))
    row = await cur.fetchone()
    if not row or row[0] == me:
        raise SilentFail()
    eid = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO echo(id,bottle_id,to_uid,content,read,created_at) VALUES(?,?,?,?,0,?)",
        (eid, bottle_id, row[0], text, now()))
    await db.execute("UPDATE bottle SET replied=1 WHERE id=?", (bottle_id,))
    await clear_pick(db, me)
    await db.commit()
    return eid


async def put_back(db: aiosqlite.Connection, me: Uid, bottle_id: str) -> None:
    """放回海里：回池，可能被下一个人捞到。"""
    await db.execute("UPDATE bottle SET picked=0 WHERE id=?", (bottle_id,))
    await clear_pick(db, me)
    await db.commit()


async def relay(db: aiosqlite.Connection, me: Uid, bottle_id: str, content: str) -> int:
    """接力一句：把这句话续在前面，瓶子继续在海里漂。"""
    text = (content or "").strip()
    if not text or len(text) > PARAMS.max_len:
        raise SilentFail()
    await check_and_bump(db, me, "bottle_reply", PARAMS.reply_daily)
    cur = await db.execute("SELECT content,chain FROM bottle WHERE id=?", (bottle_id,))
    row = await cur.fetchone()
    if not row:
        raise SilentFail()
    chain = (row[1] or 0) + 1
    await db.execute(
        "UPDATE bottle SET content=?, chain=?, picked=0, replied=0, "
        "status='floating', released_at=? WHERE id=?",
        (text, chain, now(), bottle_id))          # 接力句替换正文，接力的痕迹只留链数
    await clear_pick(db, me)
    await db.commit()
    return chain


async def bury(db: aiosqlite.Connection, me: Uid, bottle_id: str) -> None:
    """海葬旧句：自己投过的一句，从海里彻底沉掉。"""
    await db.execute(
        "UPDATE bottle SET walled=1, status='buried' WHERE id=? AND author=?",
        (bottle_id, me))
    await db.commit()


async def my_tide(db: aiosqlite.Connection, me: Uid, limit: int = 12) -> list[tuple]:
    """我的潮汐：自己投过的话，按时间倒序（含还在等潮的）。"""
    cur = await db.execute(
        "SELECT id,content,created_at,status,space,chain FROM bottle WHERE author=? "
        "ORDER BY created_at DESC LIMIT ?", (me, limit))
    return list(await cur.fetchall())


async def tide_waiting(db: aiosqlite.Connection, me: Uid) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM bottle WHERE author=? AND status='waiting'", (me,))
    return (await cur.fetchone())[0]


def next_tide_ts(ts: float | None = None) -> float:
    """下一次涨潮（0 点 / 12 点）。"""
    from .engine import next_tide
    return next_tide(time.time() if ts is None else ts)
