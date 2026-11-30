"""统计：我的海 / 海图 / 榜单需要的聚合查询。"""
from __future__ import annotations

import aiosqlite

from ..config import PARAMS
from ..models import Uid, today


async def my_stats(db: aiosqlite.Connection, uid: Uid) -> dict:
    async def one(sql: str) -> int:
        cur = await db.execute(sql, (uid,))
        return (await cur.fetchone())[0]

    cur = await db.execute(
        "SELECT COUNT(*) FROM bond WHERE (uid_a=? OR uid_b=?) AND status='active'",
        (uid, uid))
    bonds = (await cur.fetchone())[0]

    return {
        "cast": await one("SELECT COUNT(*) FROM bottle WHERE author=?"),
        "picked": (await (await db.execute(
            "SELECT COALESCE(SUM(picked),0) FROM bottle WHERE author=?", (uid,))).fetchone())[0],
        "replied": (await (await db.execute(
            "SELECT COALESCE(SUM(replied),0) FROM bottle WHERE author=?", (uid,))).fetchone())[0],
        "bonds": bonds,
        "echoes": await one("SELECT COUNT(*) FROM echo WHERE to_uid=? AND read=1"),
        "warmth": await one("SELECT COUNT(*) FROM older WHERE uid=? AND kind='warmth'"),
        "capsules": await one(
            "SELECT COUNT(*) FROM capsule WHERE uid=? AND delivered=0"),
        "wall": await one("SELECT COUNT(*) FROM wall WHERE uid=?"),
    }


async def group_map(db: aiosqlite.Connection, group_id: str) -> dict:
    async def total(sql: str) -> int:
        cur = await db.execute(sql)
        return (await cur.fetchone())[0]

    today_n = 0
    cur = await db.execute(
        "SELECT n FROM group_activity WHERE group_id=? AND day=?", (group_id, today()))
    row = await cur.fetchone()
    if row:
        today_n = row[0]
    return {
        "people": await total("SELECT COUNT(*) FROM account"),
        "bottles": await total("SELECT COUNT(*) FROM bottle"),
        "bonds": await total("SELECT COUNT(*) FROM bond WHERE status='active'"),
        "echoes": await total("SELECT COUNT(*) FROM echo"),
        "wall": await total("SELECT COUNT(*) FROM wall"),
        "today_messages": today_n,
    }


async def top_bonds(db: aiosqlite.Connection, limit: int = 10) -> list[tuple]:
    cur = await db.execute(
        "SELECT uid_a, uid_b, affinity FROM bond WHERE status='active' "
        "ORDER BY affinity DESC LIMIT ?", (limit,))
    return list(await cur.fetchall())


def tier_name(affinity: int) -> str:
    return PARAMS.tier(affinity)
