"""一次性数据迁移：把「同一个 openid 在多个群各一张名片」合并成一张。

旧逻辑按 `(openid, source)` 查身份，同一个 QQ 号在不同群被当成不同人，
每进一个群就注册一次。改成全局身份后，历史数据里会留下重复档案，需要合并：

- 同一个 openid 名下的多张名片，保留**最早创建**的那张（created_at 最小）
- 其余名片上挂的瓶子、回音、牵绊、墙、胶囊、往来、每日计数全部搬到保留的那张
- 撞主键/唯一约束的按「保留原值、计数相加、关系取较强那条」处理
- 最后删掉重复的 account 行

用法（在服务器上，停服务后执行）：
    /opt/qqbot-core/.venv/bin/python3 -m seaside.migrate /opt/qqbot-core/data/seaside.db

可重复执行：没有重复档案时什么都不做。
"""
from __future__ import annotations

import asyncio
import sys

import aiosqlite

from .db import open_db


async def _remap_bond(db: aiosqlite.Connection, old: str, keep: str) -> None:
    """搬牵绊。同一对人在不同群可能各有一条，合并时保留更强的、删掉另一条。"""
    cur = await db.execute(
        "SELECT bond_id,uid_a,uid_b,type,status,initiated_by,dissolve_by,dissolve_at,"
        "since,affinity,last_act FROM bond WHERE uid_a=? OR uid_b=?", (old, old))
    rows = await cur.fetchall()
    for (bid, ua, ub, kind, status, by, dby, dat, since, aff, la) in rows:
        na, nb = (keep if ua == old else ua), (keep if ub == old else ub)
        if na == nb:                       # 自己跟自己，丢掉
            await db.execute("DELETE FROM bond WHERE bond_id=?", (bid,))
            continue
        lo, hi = (na, nb) if na < nb else (nb, na)
        cur2 = await db.execute(
            "SELECT bond_id,status,affinity FROM bond WHERE uid_a=? AND uid_b=? AND bond_id<>?",
            (lo, hi, bid))
        other = await cur2.fetchone()
        if other is None:
            await db.execute(
                "UPDATE bond SET uid_a=?, uid_b=?, initiated_by=?, dissolve_by=? WHERE bond_id=?",
                (lo, hi, keep if by == old else by,
                 keep if dby == old else dby, bid))
            continue
        # 已有同一对：活跃状态优先，其次亲密度高的；另一条删掉
        rank = {"active": 3, "dissolving": 2, "pending": 1, "ended": 0}
        keep_other = (rank.get(other[1], 0), other[2]) >= (rank.get(status, 0), aff)
        if keep_other:
            await db.execute("DELETE FROM bond WHERE bond_id=?", (bid,))
        else:
            await db.execute("DELETE FROM bond WHERE bond_id=?", (other[0],))
            await db.execute(
                "UPDATE bond SET uid_a=?, uid_b=?, initiated_by=?, dissolve_by=? WHERE bond_id=?",
                (lo, hi, keep if by == old else by,
                 keep if dby == old else dby, bid))


async def _remap_relation(db: aiosqlite.Connection, old: str, keep: str) -> None:
    cur = await db.execute(
        "SELECT from_uid,to_uid,affinity,last_act,gift_count FROM relation "
        "WHERE from_uid=? OR to_uid=?", (old, old))
    for (f, t, aff, la, gc) in await cur.fetchall():
        nf, nt = (keep if f == old else f), (keep if t == old else t)
        if nf == nt:
            continue
        await db.execute(
            "INSERT INTO relation(from_uid,to_uid,affinity,last_act,gift_count) "
            "VALUES(?,?,?,?,?) ON CONFLICT(from_uid,to_uid) DO UPDATE SET "
            "affinity=MAX(affinity,excluded.affinity), "
            "last_act=MAX(last_act,excluded.last_act), "
            "gift_count=MAX(gift_count,excluded.gift_count)",
            (nf, nt, aff, la, gc))
    await db.execute("DELETE FROM relation WHERE from_uid=? OR to_uid=?", (old, old))


async def _remap_daily(db: aiosqlite.Connection, old: str, keep: str) -> None:
    cur = await db.execute("SELECT day,act,n FROM daily WHERE uid=?", (old,))
    for day, act, n in await cur.fetchall():
        await db.execute(
            "INSERT INTO daily(uid,day,act,n) VALUES(?,?,?,?) ON CONFLICT(uid,day,act) "
            "DO UPDATE SET n=n+excluded.n", (keep, day, act, n))
    await db.execute("DELETE FROM daily WHERE uid=?", (old,))


async def _remap_uid(db: aiosqlite.Connection, old: str, keep: str) -> None:
    """把 old 这张名片上的全部痕迹搬到 keep 上。"""
    await db.execute("UPDATE identity SET uid=? WHERE uid=?", (keep, old))
    await db.execute("UPDATE bottle SET author=? WHERE author=?", (keep, old))
    await db.execute("UPDATE echo SET to_uid=? WHERE to_uid=?", (keep, old))
    await db.execute("UPDATE older SET uid=? WHERE uid=?", (keep, old))
    await db.execute("UPDATE wall SET uid=? WHERE uid=?", (keep, old))
    await db.execute("UPDATE capsule SET uid=? WHERE uid=?", (keep, old))
    await _remap_relation(db, old, keep)
    await _remap_bond(db, old, keep)
    await _remap_daily(db, old, keep)
    # 这几张是「当前状态」，冲突时以保留的那张为准
    await db.execute(
        "INSERT OR IGNORE INTO meet(scope,uid,at) SELECT scope,?,at FROM meet WHERE uid=?",
        (keep, old))
    await db.execute("DELETE FROM meet WHERE uid=?", (old,))
    await db.execute("DELETE FROM pending_pick WHERE uid=?", (old,))


async def merge_duplicate_accounts(db: aiosqlite.Connection) -> list[tuple[str, str, int]]:
    """合并重复档案，返回 [(openid, 保留的 uid, 合并前名片数)]。"""
    cur = await db.execute(
        "SELECT openid, GROUP_CONCAT(uid) FROM identity "
        "GROUP BY openid HAVING COUNT(DISTINCT uid) > 1")
    report: list[tuple[str, str, int]] = []
    for openid, uids_csv in await cur.fetchall():
        uids = sorted({u for u in (uids_csv or "").split(",") if u})
        if len(uids) < 2:
            continue
        marks = ",".join("?" * len(uids))
        rows = await (await db.execute(
            f"SELECT uid,name,created_at,last_seen FROM account WHERE uid IN ({marks})",
            uids)).fetchall()
        if not rows:
            continue
        # 名片号用最早那张（最先绑定的，最稳定）
        keep = sorted(rows, key=lambda r: (r[2], r[0]))[0][0]
        # 名字用他自己起的：保留的那张如果是自动名（旅人XXXX），
        # 就改用最近一次真正输入过的名字，别把人后来起的名字盖掉
        keep_name = next(r[1] for r in rows if r[0] == keep)
        if keep_name.startswith("旅人"):
            typed = [r for r in rows if not r[1].startswith("旅人")]
            if typed:
                keep_name = max(typed, key=lambda r: r[3])[1]
                await db.execute("UPDATE account SET name=? WHERE uid=?", (keep_name, keep))
        for old in uids:
            if old == keep:
                continue
            await _remap_uid(db, old, keep)
            await db.execute("DELETE FROM account WHERE uid=?", (old,))
        await db.commit()
        report.append((openid, keep, len(uids)))
    return report


async def main(path: str) -> int:
    db = await open_db(path)
    try:
        report = await merge_duplicate_accounts(db)
    finally:
        await db.close()
    if not report:
        print("没有重复档案，无需合并。")
        return 0
    for openid, keep, n in report:
        print(f"{openid[:8]}… → {keep}（{n} 张合成 1 张）")
    print(f"共合并 {len(report)} 个平台 ID。")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python -m seaside.migrate <seaside.db>")
        raise SystemExit(2)
    raise SystemExit(asyncio.run(main(sys.argv[1])))
