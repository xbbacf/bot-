"""关系层：心意（单向）/ 往来 / 风评（设计文档 §3）。"""
from __future__ import annotations

import aiosqlite

from ..errors import SilentFail
from ..models import Uid, now
from ..ratelimit import check_and_bump

# 往来动作 → 心意增量（设计文档 §3.1）
ACTS = {
    "问候": 1,
    "赠礼": 3,
    "邀约": 2,
    "致意": 1,
    "回应": 5,
}
SAME_PERSON_DAILY = 3     # 每人对同一人每天最多 3 次往来
AFFINITY_CAP = 100
BOND_DAILY_BONUS = 5      # 牵绊双方当天首次往来 +5 亲密值


async def act(db: aiosqlite.Connection, a: Uid, b: Uid, kind: str) -> int:
    """发起一次往来，返回对方对你的心意值。"""
    if a == b or kind not in ACTS:
        raise SilentFail()
    cur = await db.execute("SELECT 1 FROM account WHERE uid=?", (b,))
    if not await cur.fetchone():
        raise SilentFail()

    await check_and_bump(db, a, f"act:{b}", SAME_PERSON_DAILY)
    delta = ACTS[kind]

    cur = await db.execute(
        "SELECT affinity FROM relation WHERE from_uid=? AND to_uid=?", (a, b))
    row = await cur.fetchone()
    current = row[0] if row else 0
    new = min(AFFINITY_CAP, current + delta)
    await db.execute(
        "INSERT INTO relation(from_uid,to_uid,affinity,last_act,gift_count) "
        "VALUES(?,?,?,?,1) ON CONFLICT(from_uid,to_uid) DO UPDATE SET "
        "affinity=?, last_act=?, gift_count=gift_count+1",
        (a, b, new, now(), new, now()))
    # 旧事：留一条只对本人可见的痕迹，作为回响的内容源
    await db.execute(
        "INSERT INTO older(uid,kind,detail,at) VALUES(?,'event',?,?)",
        (b, f"有人向你{kind}", now()))
    await db.commit()

    await _bond_bonus(db, a, b)
    await maybe_update_title(db, b)
    return new


async def _bond_bonus(db: aiosqlite.Connection, a: Uid, b: Uid) -> None:
    """牵绊双方当天第一次往来，给这段牵绊 +5 亲密值。"""
    lo, hi = (a, b) if str(a) < str(b) else (b, a)
    cur = await db.execute(
        "SELECT bond_id FROM bond WHERE uid_a=? AND uid_b=? AND status='active'",
        (lo, hi))
    row = await cur.fetchone()
    if not row:
        return
    try:
        await check_and_bump(db, a, f"bond:{row[0]}", 1)
    except SilentFail:
        return
    await db.execute(
        "UPDATE bond SET affinity=min(9999, affinity+?), last_act=? WHERE bond_id=?",
        (BOND_DAILY_BONUS, now(), row[0]))
    await db.commit()


async def maybe_update_title(db: aiosqlite.Connection, uid: Uid) -> None:
    """倒影：收到足够多的往来后，由他人行为生成称号（本人改不了）。"""
    cur = await db.execute(
        "SELECT COUNT(*), COALESCE(SUM(gift_count),0) FROM relation WHERE to_uid=?", (uid,))
    people, gifts = await cur.fetchone()
    title = None
    if people >= 10:
        title = "被很多人记住的人"
    elif people >= 5:
        title = "总被人惦记的人"
    elif gifts >= 5:
        title = "收下了不少心意的人"
    if title:
        await db.execute(
            "UPDATE account SET title=? WHERE uid=? AND (title='' OR title IS NULL)",
            (title, uid))
        await db.commit()


async def affinity_between(db: aiosqlite.Connection, a: Uid, b: Uid) -> int:
    cur = await db.execute(
        "SELECT affinity FROM relation WHERE from_uid=? AND to_uid=?", (a, b))
    row = await cur.fetchone()
    return row[0] if row else 0


async def top_incoming(db: aiosqlite.Connection, uid: Uid, limit: int = 10) -> list[tuple]:
    cur = await db.execute(
        "SELECT from_uid, affinity FROM relation WHERE to_uid=? AND affinity>0 "
        "ORDER BY affinity DESC LIMIT ?", (uid, limit))
    return list(await cur.fetchall())


async def reputation(db: aiosqlite.Connection, uid: Uid) -> tuple[str, int]:
    """风评：被多少人主动往来过（只解锁动作，不给数值）。"""
    cur = await db.execute(
        "SELECT COUNT(*) FROM relation WHERE to_uid=? AND affinity>0", (uid,))
    n = (await cur.fetchone())[0]
    if n >= 10:
        return "群里知名", n
    if n >= 3:
        return "熟人不少", n
    return "默默无闻", n


async def top_reputation(db: aiosqlite.Connection, limit: int = 10) -> list[tuple]:
    cur = await db.execute(
        "SELECT to_uid, COUNT(*) AS n FROM relation WHERE affinity>0 "
        "GROUP BY to_uid ORDER BY n DESC LIMIT ?", (limit,))
    return list(await cur.fetchall())
