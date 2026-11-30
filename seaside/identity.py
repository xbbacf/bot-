"""身份层：openid → uid（名片号）唯一映射。

关键点：**名片跟平台 openid 走，不跟群走**。
同一个 QQ 号在群里和私聊里拿到的 openid 是同一个，所以不同群、不同私聊
共用一张名片，不需要每个群注册一次。`source` 只用来记「在哪个场景见过」，
不再参与查重；identity 表按 (openid, source) 存多行，但都指向同一个 uid。
"""
from __future__ import annotations

import random
import string

import aiosqlite

from .models import Account, OpenId, Uid, now

_ALPHABET = string.ascii_uppercase + string.digits


def gen_uid() -> Uid:
    return Uid("#" + "".join(random.choices(_ALPHABET, k=5)))


async def find_by_openid(db: aiosqlite.Connection, openid: OpenId) -> Uid | None:
    """全局查：这个平台 ID 有没有名片（不分群、不分私聊）。"""
    cur = await db.execute(
        "SELECT uid FROM identity WHERE openid=? ORDER BY last_seen LIMIT 1", (openid,))
    row = await cur.fetchone()
    return Uid(row[0]) if row else None


async def _touch(db: aiosqlite.Connection, openid: OpenId, uid: Uid, source: str) -> None:
    """刷新时间，并把当前场景补进 identity（只影响「在哪见过」，不影响名片）。"""
    ts = now()
    await db.execute("UPDATE identity SET last_seen=? WHERE openid=?", (ts, openid))
    await db.execute(
        "INSERT OR IGNORE INTO identity(openid,uid,source,last_seen) VALUES(?,?,?,?)",
        (openid, uid, source, ts),
    )
    await db.execute("UPDATE account SET last_seen=? WHERE uid=?", (ts, uid))
    await db.commit()


async def find_uid(db: aiosqlite.Connection, openid: OpenId, source: str) -> Uid | None:
    """只查不建：没注册过返回 None；注册过就返回全局那张名片。"""
    uid = await find_by_openid(db, openid)
    if uid is None:
        return None
    await _touch(db, openid, uid, source)
    return uid


async def register(
    db: aiosqlite.Connection, openid: OpenId, source: str, name: str
) -> Uid:
    """首次注册：平台 ID 绑定一张名片，名片号固定。

    已经在别的群注册过就直接复用那张名片，**不再新建**，名字也不覆盖
    （名字是用户自己的，不能被另一个群的首次触碰改掉）。
    """
    existing = await find_by_openid(db, openid)
    if existing:
        await _touch(db, openid, existing, source)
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
    uid = await find_by_openid(db, openid)
    if uid is not None:
        await _touch(db, openid, uid, source)
        return uid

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
        "INSERT OR IGNORE INTO identity(openid,uid,source,last_seen) VALUES(?,?,?,?)",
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
