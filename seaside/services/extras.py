"""新玩法：灯塔、共写、海规共创、心情印记、沉默权、我的潮汐。

都只生产关系/话题/记忆，不产任何数值。
"""
from __future__ import annotations

import time

import aiosqlite

from ..config import MOODS, PARAMS
from ..errors import SilentFail
from ..models import Uid, now

MOOD_TTL = 6 * 3600          # 心情印记只活 6 小时，不留档


# ---------------- 灯塔 ----------------
async def give_lamp(db: aiosqlite.Connection, gid: str, me: Uid, to: Uid) -> None:
    if me == to:
        raise SilentFail()
    await db.execute(
        "INSERT INTO lamp(gid,to_uid,from_uid,at) VALUES(?,?,?,?)",
        (gid or "", to, me, now()))
    await db.commit()


async def lamp_count(db: aiosqlite.Connection, gid: str) -> int:
    cur = await db.execute(
        "SELECT COUNT(*) FROM lamp WHERE gid=? AND at>?", (gid or "", now() - 86400))
    return (await cur.fetchone())[0]


# ---------------- 共写一句 ----------------
async def cowrite_add(db: aiosqlite.Connection, gid: str, me: Uid, text: str) -> int:
    """往同一片海添一句；攒够 3 个人自动成一句风声。返回已有句数。"""
    body = (text or "").strip()
    if not body or len(body) > PARAMS.max_len:
        raise SilentFail()
    ts = now()
    await db.execute(
        "INSERT INTO cowrite(gid,uid,text,at) VALUES(?,?,?,?)", (gid, me, body, ts))
    cur = await db.execute(
        "SELECT COUNT(DISTINCT uid) FROM cowrite WHERE gid=? AND used=0", (gid,))
    n = (await cur.fetchone())[0]
    if n >= 3:                                   # 三个人各写一句 → 合成一段合写
        cur = await db.execute(
            "SELECT text FROM cowrite WHERE gid=? AND used=0 ORDER BY at LIMIT 3", (gid,))
        parts = [r[0] for r in await cur.fetchall()]
        await db.execute("UPDATE cowrite SET used=1 WHERE gid=? AND used=0", (gid,))
        await db.execute(
            "INSERT INTO rumor(content,scope,at) VALUES(?,?,?)",
            ("；".join(parts), "public", ts))
        await db.commit()
        return 0
    await db.commit()
    return n


# ---------------- 海规共创 ----------------
async def propose_rule(db: aiosqlite.Connection, me: Uid, text: str) -> int:
    body = (text or "").strip()
    if not 4 <= len(body) <= PARAMS.max_len:
        raise SilentFail()
    cur = await db.execute(
        "INSERT INTO sea_rule(content,by_uid,at) VALUES(?,?,?)", (body, me, now()))
    await db.commit()
    return cur.lastrowid


async def keep_rule(db: aiosqlite.Connection, me: Uid, rid: int) -> int:
    await db.execute(
        "INSERT OR IGNORE INTO rule_keep(rule_id,uid,at) VALUES(?,?,?)", (rid, me, now()))
    cur = await db.execute("SELECT COUNT(*) FROM rule_keep WHERE rule_id=?", (rid,))
    n = (await cur.fetchone())[0]
    if n >= 3:                                   # 3 人「我守」→ 生效
        await db.execute("UPDATE sea_rule SET active=1, kept=? WHERE id=?", (n, rid))
    else:
        await db.execute("UPDATE sea_rule SET kept=? WHERE id=?", (n, rid))
    await db.commit()
    return n


async def rules(db: aiosqlite.Connection, limit: int = 5) -> list[tuple]:
    cur = await db.execute(
        "SELECT id,content,kept,active FROM sea_rule ORDER BY active DESC, kept DESC, id DESC "
        "LIMIT ?", (limit,))
    return list(await cur.fetchall())


# ---------------- 心情印记（只影响配图，不留档） ----------------
async def set_mood(db: aiosqlite.Connection, me: Uid, mood: str) -> str:
    if mood not in MOODS:
        raise SilentFail()
    await db.execute(
        "INSERT INTO meta(k,v,at) VALUES(?,?,?) ON CONFLICT(k) DO UPDATE SET "
        "v=excluded.v, at=excluded.at", (f"mood:{me}", mood, now()))
    await db.execute("UPDATE account SET mood=? WHERE uid=?", (mood, me))
    await db.commit()
    return mood


async def get_mood(db: aiosqlite.Connection, me: Uid) -> str:
    cur = await db.execute("SELECT v,at FROM meta WHERE k=?", (f"mood:{me}",))
    row = await cur.fetchone()
    if not row or time.time() - row[1] > MOOD_TTL:
        return ""
    return row[0]


# ---------------- 沉默权 ----------------
async def set_only(db: aiosqlite.Connection, me: Uid, mode: str) -> str:
    """cast 只投 / scoop 只捞 / '' 都行。"""
    if mode not in ("cast", "scoop", ""):
        raise SilentFail()
    await db.execute("UPDATE account SET only=? WHERE uid=?", (mode, me))
    await db.commit()
    return mode


async def get_only(db: aiosqlite.Connection, me: Uid) -> str:
    cur = await db.execute("SELECT only FROM account WHERE uid=?", (me,))
    row = await cur.fetchone()
    return (row[0] if row else "") or ""
