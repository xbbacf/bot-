"""面板渲染：一条消息发完，风格统一（设计文档 §7），文案随机取。"""
from __future__ import annotations

import aiosqlite

from .config import PARAMS
from .models import Uid
from .services import capsule, relation, resonance
from .texts import pick

BAR = "━━━━━━━━━━━━"


async def render_menu() -> str:
    """一级菜单：只留一句话介绍，不堆功能清单。"""
    return "\n".join([
        "🌊 海边 · 菜单",
        BAR,
        "把话交给海，等一个陌生人接住。",
        "",
        "🍾 漂流瓶 · 把话交给海，等一个陌生人捞起",
        "🪢 关系　 · 心意、往来与牵绊，慢慢长出来",
        "🎐 记忆　 · 旧事、回响，和写给未来的胶囊",
        "🌊 群体　 · 整个群的海况、风声与榜单",
        "🪪 我　　 · 你的名片、名字，和海里的痕迹",
        "⚙ 设置　 · 匿名、低潮，也可以彻底离开",
        BAR,
        f"🌙 {pick('mood')}",
    ])


async def render_main(db: aiosqlite.Connection, uid: Uid) -> str:
    acc = await (await db.execute(
        "SELECT name,bio,title,status FROM account WHERE uid=?", (uid,))).fetchone()
    if not acc:
        return "🌫 海面很安静。"
    name, bio, title, status = acc
    nbond = (await (await db.execute(
        "SELECT COUNT(*) FROM bond WHERE (uid_a=? OR uid_b=?) AND status='active'",
        (uid, uid))).fetchone())[0]
    necho = (await (await db.execute(
        "SELECT COUNT(*) FROM echo WHERE to_uid=? AND read=0", (uid,))).fetchone())[0]
    nwarm = (await (await db.execute(
        "SELECT COUNT(*) FROM older WHERE uid=? AND kind='warmth'", (uid,))).fetchone())[0]
    npend = (await (await db.execute(
        "SELECT COUNT(*) FROM bond WHERE (uid_a=? OR uid_b=?) AND status='pending'",
        (uid, uid))).fetchone())[0]
    rep, _n = await relation.reputation(db, uid)
    nres = await resonance.count(db, uid)
    ncap = await capsule.waiting(db, uid)

    status_tip = {"anonymous": "🌗 全局匿名", "lowtide": "🌑 低潮"}.get(status, "☀️ 正常")

    lines = [
        "🪪 海边 · 名片",
        BAR,
        f"🪪 {uid}  {title or name}",
        f"💬 「{bio or '还没有留下话'}」",
        BAR,
        f"🌤 风评 · {rep}",
        f"🪢 牵绊 {nbond}   🔥 余温 {nwarm}   🎐 回响 {nres}",
        f"👤 状态 · {status_tip}",
    ]
    todo = []
    if necho:
        todo.append(f"📮 {necho} 封回音")
    if npend:
        todo.append(f"🤝 {npend} 条申请")
    if ncap:
        todo.append(f"⏳ {ncap} 个胶囊")
    if todo:
        lines.append("　".join(todo))
    lines += [BAR, f"🌙 {pick('mood')}"]

    tease = await resonance.maybe_recall(db, uid)
    if tease:
        lines += ["", f"🎐 回响 · {tease}"]

    for text in await capsule.take_due(db, uid):
        lines += ["", f"⏳ 胶囊到期 · {text}"]

    return "\n".join(lines)


async def render_bond_line(db: aiosqlite.Connection, uid: Uid, row: tuple) -> str:
    """row: (bond_id, uid_a, uid_b, type, status, affinity, dissolve_at)"""
    bid, a, b, kind, status, affinity, dissolve_at = row
    other = b if a == uid else a
    if status == "active":
        return f"{other} · {kind} · {PARAMS.tier(affinity)}（{affinity}）"
    if status == "pending":
        return f"{other} · {kind} · 等待回应"
    if status == "dissolving":
        return f"{other} · {kind} · 解除中"
    return f"{other} · {kind}"
