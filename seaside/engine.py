"""时间引擎 + 待领事件总线（设计文档 v2 §0）。

官方机器人没有主动推送权限，所以「到点触发」的事件一律不 push：
写进 inbox(delivered=0)，等这个人下次主动触发时结算并顺手带出，一次最多 2 条。
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta

import aiosqlite

from . import config as C
from .models import Uid, now


# ---------------- 时间氛围 ----------------
def tide_slot(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d:%Y-%m-%d}-{'00' if d.hour < 12 else '12'}"


def next_tide(ts: float) -> float:
    d = datetime.fromtimestamp(ts)
    base = d.replace(minute=0, second=0, microsecond=0)
    for h in C.TIDE_HOURS:
        cand = base.replace(hour=h)
        if cand.timestamp() > ts:
            return cand.timestamp()
    return (base + timedelta(days=1)).replace(hour=min(C.TIDE_HOURS)).timestamp()


def solar_term(ts: float) -> tuple[str, str] | None:
    d = datetime.fromtimestamp(ts)
    for m, day, name, text in C.SOLAR_TERMS:
        if (d.month, d.day) == (m, day):
            return name, text
    for m, day, name, text in C.SOLAR_TERMS:      # 前后一天也算氛围延伸
        try:
            if abs((d.date() - date(d.year, m, day)).days) == 1:
                return name, text
        except ValueError:
            pass
    return None


def moon_phase(ts: float) -> str:
    new_moon = date(*C.MOON_NEW_MOON)
    p = ((date.fromtimestamp(ts) - new_moon).days % C.MOON_CYCLE) / C.MOON_CYCLE
    if p < 0.03 or p > 0.97:
        return "新月"
    if p < 0.22:
        return "蛾眉月"
    if p < 0.28:
        return "上弦月"
    if p < 0.47:
        return "盈凸月"
    if p < 0.53:
        return "满月"
    if p < 0.72:
        return "亏凸月"
    if p < 0.78:
        return "下弦月"
    return "残月"


def is_deep_night(ts: float) -> bool:
    h = datetime.fromtimestamp(ts).hour
    a, b = C.DEEP_NIGHT
    return h >= a or h < b


def season_event(ts: float) -> tuple[str, str] | None:
    d = date.fromtimestamp(ts)
    for (m1, d1), (m2, d2), name, text in C.SEASON_EVENTS:
        if date(d.year, m1, d1) <= d <= date(d.year, m2, d2):
            return name, text
    return None


def sea_state(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    if is_deep_night(ts):
        return "雾夜"
    ph = moon_phase(ts)
    if ph == "满月":
        return "满月"
    if ph == "新月":
        return "退潮"
    h = datetime.fromtimestamp(ts).hour
    if 6 <= h < 12:
        return "涨潮"
    if 18 <= h < 23 and ph in ("残月", "亏凸月"):
        return "退潮"
    return "平静"


def state_line(ts: float | None = None) -> str:
    """海况一行：节气 > 季节事件 > 常规状态。"""
    ts = time.time() if ts is None else ts
    st = sea_state(ts)
    term = solar_term(ts)
    ev = season_event(ts)
    head = f"{st} · {C.SEA_STATES.get(st, '')}"
    if ev:
        head = f"{ev[0]} · {ev[1]}"
    if term:
        head = f"{term[0]} · {term[1]}"
    return head


# ---------------- 待领事件 ----------------
async def push(db: aiosqlite.Connection, uid: Uid, kind: str, text: str) -> None:
    await db.execute(
        "INSERT INTO inbox(uid,kind,payload,created_at) VALUES(?,?,?,?)",
        (uid, kind, json.dumps({"text": text}, ensure_ascii=False), now()))
    await db.commit()


async def drain(db: aiosqlite.Connection, uid: Uid, limit: int = 2) -> list[str]:
    """取出最多 limit 条待领事件并标记已领。"""
    cur = await db.execute(
        "SELECT id,payload FROM inbox WHERE uid=? AND delivered=0 ORDER BY id LIMIT ?",
        (uid, limit))
    rows = await cur.fetchall()
    if not rows:
        return []
    ids = [r[0] for r in rows]
    await db.execute(
        f"UPDATE inbox SET delivered=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
    await db.commit()
    out = []
    for _id, payload in rows:
        try:
            item = json.loads(payload)
            out.append(item.get("text", ""))
        except ValueError:
            continue
    return [x for x in out if x]


async def settle(db: aiosqlite.Connection, uid: Uid, ts: float | None = None) -> None:
    """每次主动触发时结算所有到期事件（只写 inbox，不发消息）。"""
    ts = time.time() if ts is None else ts

    # 1) 瓶子按潮入海
    await db.execute(
        "UPDATE bottle SET status='floating' WHERE status='waiting' AND released_at<=?", (ts,))

    # 2) 到期的时间胶囊
    cur = await db.execute(
        "SELECT id,content FROM capsule WHERE uid=? AND delivered=0 AND due_at<=?", (uid, ts))
    for cid, content in await cur.fetchall():
        await push(db, uid, "capsule", f"⏳ 有一句话到时间了：\n「{content}」")
        await db.execute("UPDATE capsule SET delivered=1 WHERE id=?", (cid,))

    # 3) 牵绊解除到期 → ended + 余温
    cur = await db.execute(
        "SELECT bond_id,uid_a,uid_b FROM bond WHERE status='dissolving' "
        "AND dissolve_at<=? AND (uid_a=? OR uid_b=?)", (ts, uid, uid))
    for bid, a, b in await cur.fetchall():
        other = b if a == uid else a
        await db.execute("UPDATE bond SET status='ended' WHERE bond_id=?", (bid,))
        await db.execute(
            "INSERT INTO older(uid,kind,detail,at) VALUES(?,?,?,?)",
            (uid, "warmth", f"一段牵绊停在了 {other}", ts))
        await push(db, uid, "dissolve", "一段牵绊停在了这里，它变成了余温。")

    # 4) 申请超时
    await db.execute(
        "UPDATE bond SET status='expired' WHERE status='pending' AND since<?",
        (ts - C.PARAMS.bond_pending_ttl,))

    # 5) 有人为你点过灯
    cur = await db.execute(
        "SELECT id FROM lamp WHERE to_uid=? AND seen=0", (uid,))
    lamps = await cur.fetchall()
    if lamps:
        await db.execute(
            f"UPDATE lamp SET seen=1 WHERE id IN ({','.join('?' * len(lamps))})",
            [r[0] for r in lamps])
        await push(db, uid, "lamp", "🏮 今晚有盏灯为你亮着。不说是谁。")

    # 6) 生日
    cur = await db.execute("SELECT birthday FROM account WHERE uid=?", (uid,))
    row = await cur.fetchone()
    if row and row[0] and date.fromtimestamp(ts).strftime("%m-%d") == row[0]:
        key = f"birthday:{uid}:{date.fromtimestamp(ts):%Y}"
        done = await (await db.execute("SELECT 1 FROM meta WHERE k=?", (key,))).fetchone()
        if not done:
            await db.execute("INSERT INTO meta(k,v,at) VALUES(?,?,?)", (key, "1", ts))
            await push(db, uid, "birthday", "🎂 今天是你登记的那天，海记得。")

    # 7) 封瓶到点
    cur = await db.execute(
        "SELECT id,content FROM bottle WHERE author=? AND sealed_until>0 AND sealed_until<=?",
        (uid, ts))
    for bid, content in await cur.fetchall():
        await db.execute(
            "UPDATE bottle SET sealed_until=0, status='floating', walled=0 WHERE id=?", (bid,))
        await push(db, uid, "sealed", f"🫙 你封起来的那个瓶开了：\n「{content}」")
    await db.commit()
