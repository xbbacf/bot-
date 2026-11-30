"""牵绊：申请 / 同意 / 拒绝 / 单方解除 + 7 天冷却 / 撤销（设计文档 §3.3、§11）。"""
from __future__ import annotations

import uuid

import aiosqlite

from ..config import PARAMS
from ..errors import SilentFail
from ..models import Uid, now
from ..ratelimit import check_and_bump

BOND_TYPES = ("知己", "搭档", "宿敌", "引路人")


def _ordered(a: Uid, b: Uid) -> tuple[Uid, Uid]:
    return (a, b) if str(a) < str(b) else (b, a)


async def request_bond(
    db: aiosqlite.Connection, a: Uid, b: Uid, kind: str = "知己", note: str = ""
) -> str:
    if a == b or kind not in BOND_TYPES:
        raise SilentFail()
    lo, hi = _ordered(a, b)
    cur = await db.execute(
        "SELECT 1 FROM bond WHERE uid_a=? AND uid_b=? "
        "AND status IN ('pending','active','dissolving')", (lo, hi))
    if (await cur.fetchone()):
        raise SilentFail()                      # 已有关系，静默
    await check_and_bump(db, a, "bind", PARAMS.bond_daily)
    bid = uuid.uuid4().hex
    await db.execute(
        "INSERT INTO bond(bond_id,uid_a,uid_b,type,status,initiated_by,since,last_act) "
        "VALUES(?,?,?,?,'pending',?,?,?)",
        (bid, lo, hi, kind, a, now(), now()))
    await db.commit()
    return bid


async def _get(db: aiosqlite.Connection, bond_id: str) -> tuple | None:
    cur = await db.execute(
        "SELECT bond_id,uid_a,uid_b,type,status,initiated_by,dissolve_by,dissolve_at,"
        "since,affinity FROM bond WHERE bond_id=?", (bond_id,))
    return await cur.fetchone()


async def find_by_prefix(db: aiosqlite.Connection, prefix: str) -> str | None:
    cur = await db.execute(
        "SELECT bond_id FROM bond WHERE bond_id LIKE ?", (prefix + "%",))
    row = await cur.fetchone()
    return row[0] if row else None


async def accept_bond(db: aiosqlite.Connection, bond_id: str, by: Uid) -> None:
    row = await _get(db, bond_id)
    if not row or row[4] != "pending" or by not in (row[1], row[2]):
        raise SilentFail()
    await db.execute(
        "UPDATE bond SET status='active', since=?, affinity=affinity+50 WHERE bond_id=?",
        (now(), bond_id))
    await db.commit()


async def reject_bond(db: aiosqlite.Connection, bond_id: str, by: Uid) -> None:
    row = await _get(db, bond_id)
    if not row or row[4] != "pending" or by not in (row[1], row[2]):
        raise SilentFail()
    await db.execute("UPDATE bond SET status='ended' WHERE bond_id=?", (bond_id,))
    await db.commit()


async def dissolve_bond(db: aiosqlite.Connection, bond_id: str, by: Uid) -> None:
    row = await _get(db, bond_id)
    if not row or row[4] != "active" or by not in (row[1], row[2]):
        raise SilentFail()
    await db.execute(
        "UPDATE bond SET status='dissolving', dissolve_by=?, dissolve_at=? WHERE bond_id=?",
        (by, now() + PARAMS.bond_cooldown, bond_id))
    await db.commit()


async def undo_dissolve(db: aiosqlite.Connection, bond_id: str, by: Uid) -> None:
    row = await _get(db, bond_id)
    if not row or row[4] != "dissolving" or row[6] != by:
        raise SilentFail()
    await db.execute(
        "UPDATE bond SET status='active', dissolve_by=NULL, dissolve_at=NULL WHERE bond_id=?",
        (bond_id,))
    await db.commit()


async def touch_affinity(db: aiosqlite.Connection, bond_id: str, delta: int) -> None:
    await db.execute(
        "UPDATE bond SET affinity=max(0,min(9999,affinity+?)), last_act=? WHERE bond_id=?",
        (delta, now(), bond_id))
    await db.commit()


async def list_bonds(
    db: aiosqlite.Connection, uid: Uid, statuses: tuple[str, ...] = ("active",)
) -> list[tuple]:
    marks = ",".join("?" * len(statuses))
    cur = await db.execute(
        f"SELECT bond_id,uid_a,uid_b,type,status,affinity,dissolve_at FROM bond "
        f"WHERE (uid_a=? OR uid_b=?) AND status IN ({marks}) "
        f"ORDER BY affinity DESC LIMIT ?",
        (uid, uid, *statuses, PARAMS.bond_page))
    return list(await cur.fetchall())


async def expire_pending_and_dissolving(db: aiosqlite.Connection) -> int:
    """定时任务：pending 超时失效；dissolving 到期 ended + 写余温。

    多 worker 会同时跑这个扫描，所以「结束」用带 status 条件的 UPDATE 抢占，
    只有真正改到行的那个进程写余温，避免一份关系写两条余温。
    返回结束的关系数。
    """
    t = now()
    # 申请超时：直接失效，不产生余温（没成立过的关系没有温度）
    cur = await db.execute(
        "UPDATE bond SET status='expired' WHERE status='pending' AND since<?",
        (t - PARAMS.bond_pending_ttl,))
    expired = cur.rowcount or 0

    ended = 0
    cur = await db.execute(
        "SELECT bond_id,uid_a,uid_b FROM bond WHERE status='dissolving' AND dissolve_at<=?",
        (t,))
    for bid, a, b in await cur.fetchall():
        claimed = await db.execute(
            "UPDATE bond SET status='ended', affinity=0 "
            "WHERE bond_id=? AND status='dissolving'", (bid,))
        if claimed.rowcount:
            await _to_warmth(db, a, b)
            ended += 1
    await db.commit()
    return expired + ended


async def _to_warmth(db: aiosqlite.Connection, a: Uid, b: Uid) -> None:
    for u in (a, b):
        await db.execute(
            "INSERT INTO older(uid,kind,detail,at) VALUES(?,'warmth',?,?)",
            (u, f"与 {b if u == a else a} 的余温", now()))


async def reopen(db: aiosqlite.Connection, by: Uid, other: Uid) -> str | None:
    """余温重燃：把已经结束的那段牵绊重新置为待确认。

    不能新插一行——(uid_a, uid_b) 有唯一约束，旧关系还在表里。
    """
    lo, hi = _ordered(by, other)
    cur = await db.execute(
        "SELECT bond_id FROM bond WHERE uid_a=? AND uid_b=? AND status='ended'", (lo, hi))
    row = await cur.fetchone()
    if not row:
        return None
    await db.execute(
        "UPDATE bond SET status='pending', initiated_by=?, since=?, "
        "dissolve_by=NULL, dissolve_at=NULL, affinity=? WHERE bond_id=?",
        (by, now(), 30, row[0]))
    await db.commit()
    return row[0]
