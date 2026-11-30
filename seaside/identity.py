"""身份层：openid → uid 零摩擦自动建档（设计文档 §2.3）。"""
from __future__ import annotations

import random
import string

import aiosqlite

from .models import Account, OpenId, Uid, now

_ALPHABET = string.ascii_uppercase + string.digits


def gen_uid() -> Uid:
    return Uid("#" + "".join(random.choices(_ALPHABET, k=5)))


async def find_uid(db: aiosqlite.Connection, openid: OpenId, source: str) -> Uid | None:
    """只查不建：没注册过就返回 None（注册功能会显式建档）。"""
    cur = await db.execute(
        "SELECT uid FROM identity WHERE openid=? AND source=?", (openid, source))
    row = await cur.fetchone()
    if not row:
        return None
    ts = now()
    await db.execute(
        "UPDATE identity SET last_seen=? WHERE openid=? AND source=?", (ts, openid, source))
    await db.execute("UPDATE account SET last_seen=? WHERE uid=?", (ts, row[0]))
    await db.commit()
    return Uid(row[0])


async def register(
    db: aiosqlite.Connection, openid: OpenId, source: str, name: str
) -> Uid:
    """首次注册：平台 ID（openid）绑定一张名片，名片号从此固定。"""
    existing = await find_uid(db, openid, source)
    if existing:
        return existing
    uid = gen_uid()
    while (await (await db.execute("SELECT 1 FROM account WHERE uid=?", (uid,))).fetchone()):
        uid = gen_uid()
    acc = Account(uid=uid, name=name)
    ts = now()
    await db.execute(
        "INSERT INTO account(uid,name,bio,title,status,created_at,last_seen) VALUES(?,?,?,?,?,?,?)",
        (acc.uid, acc.name, acc.bio, acc.title, acc.status, ts, ts),
    )
    await db.execute(
        "INSERT OR IGNORE INTO identity(openid,uid,source,last_seen) VALUES(?,?,?,?)",
        (openid, acc.uid, source, ts),
    )
    await db.commit()
    return acc.uid


async def resolve(db: aiosqlite.Connection, openid: OpenId, source: str) -> Uid:
    """兼容旧调用：没有就建档（新流程请用 find_uid / register）。"""
    cur = await db.execute(
        "SELECT uid FROM identity WHERE openid=? AND source=?", (openid, source))
    row = await cur.fetchone()
    if row:
        ts = now()
        await db.execute(
            "UPDATE identity SET last_seen=? WHERE openid=? AND source=?", (ts, openid, source))
        await db.execute("UPDATE account SET last_seen=? WHERE uid=?", (ts, row[0]))
        await db.commit()
        return Uid(row[0])

    uid = gen_uid()
    while (await (await db.execute("SELECT 1 FROM account WHERE uid=?", (uid,))).fetchone()):
        uid = gen_uid()
    acc = Account(uid=uid, name=f"旅人{uid[-4:]}")
    ts = now()
    await db.execute(
        "INSERT INTO account(uid,name,bio,title,status,created_at,last_seen) VALUES(?,?,?,?,?,?,?)",
        (acc.uid, acc.name, acc.bio, acc.title, acc.status, ts, ts),
    )
    await db.execute(
        "INSERT INTO identity(openid,uid,source,last_seen) VALUES(?,?,?,?)",
        (openid, acc.uid, source, ts),
    )
    await db.commit()
    return acc.uid


async def find_account(db: aiosqlite.Connection, uid: str) -> Account | None:
    cur = await db.execute(
        "SELECT uid,name,bio,title,status,created_at,last_seen FROM account WHERE uid=?",
        (uid,))
    row = await cur.fetchone()
    if not row:
        return None
    return Account(uid=Uid(row[0]), name=row[1], bio=row[2], title=row[3],
                   status=row[4], created_at=row[5], last_seen=row[6])
