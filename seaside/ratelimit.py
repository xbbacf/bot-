"""限频：先原子自增再判断，超限静默失败（设计文档 §9）。

用 RETURNING 把「自增 + 读回 + 判断」压成一条语句，避免多 worker
下先读后写被插队；提交后再抛 SilentFail，计数不会丢也不会重复提交。
"""
from __future__ import annotations

import aiosqlite

from .errors import SilentFail
from .models import Uid, today


async def check_and_bump(
    db: aiosqlite.Connection, uid: Uid, act: str, limit: int
) -> int:
    cur = await db.execute(
        "INSERT INTO daily(uid,day,act,n) VALUES(?,?,?,1) "
        "ON CONFLICT(uid,day,act) DO UPDATE SET n=n+1 RETURNING n",
        (uid, today(), act),
    )
    row = await cur.fetchone()
    n = row[0] if row else 1
    await db.commit()
    if n > limit:
        raise SilentFail()
    return n
