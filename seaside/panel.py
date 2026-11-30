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


async def account_snapshot(db: aiosqlite.Connection, uid: Uid) -> dict | None:
    """名片要展示的全部数据：文字版和图片版共用一份，避免两边口径不一致。"""
    acc = await (await db.execute(
        "SELECT name,bio,title,status FROM account WHERE uid=?", (uid,))).fetchone()
    if not acc:
        return None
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
    status_tip = {"anonymous": "全局匿名", "lowtide": "低潮"}.get(status, "正常")
    return {
        "uid": str(uid), "name": title or name, "real_name": name, "bio": bio,
        "title": title, "status": status, "status_tip": status_tip,
        "nbond": nbond, "necho": necho, "nwarm": nwarm, "npend": npend,
        "nres": nres, "ncap": ncap, "rep": rep, "mood": pick("mood"),
    }


async def render_main(db: aiosqlite.Connection, uid: Uid) -> str:
    snap = await account_snapshot(db, uid)
    if snap is None:
        return "🌫 海面很安静。"
    BAR = "━━━━━━━━━━━━"
    lines = [
        "🪪 海边 · 名片",
        BAR,
        f"🪪 {uid}  {snap['name']}",
        f"💬 「{snap['bio'] or '还没有留下话'}」",
        BAR,
        f"🌤 风评 · {snap['rep']}",
        f"🪢 牵绊 {snap['nbond']}   🔥 余温 {snap['nwarm']}   🎐 回响 {snap['nres']}",
        f"👤 状态 · {_STATUS_ICON.get(snap['status'], '☀️')} {snap['status_tip']}",
    ]
    lines += await _main_tail(db, uid, snap)
    lines += [BAR, f"🌙 {pick('mood')}"]
    return "\n".join(lines)


async def render_main_compact(db: aiosqlite.Connection, uid: Uid) -> str:
    """名片卡已经用图片承载信息时，文字只留待办和提醒，不重复造一遍。"""
    snap = await account_snapshot(db, uid)
    if snap is None:
        return "🌫 海面很安静。"
    lines = [f"🪪 {uid}  {snap['name']}"]
    lines += await _main_tail(db, uid, snap)
    lines += [f"🌙 {pick('mood')}"]
    return "\n".join(lines)


_STATUS_ICON = {"anonymous": "🌗", "lowtide": "🌑"}


async def _main_tail(db: aiosqlite.Connection, uid: Uid, snap: dict) -> list[str]:
    """名片下方的动态行：待办、回响、到期胶囊，两种渲染共用。"""
    lines: list[str] = []
    todo = []
    if snap["necho"]:
        todo.append(f"📮 {snap['necho']} 封回音")
    if snap["npend"]:
        todo.append(f"🤝 {snap['npend']} 条申请")
    if snap["ncap"]:
        todo.append(f"⏳ {snap['ncap']} 个胶囊")
    if todo:
        lines.append("")
        lines.append("　".join(todo))
    tease = await resonance.maybe_recall(db, uid)
    if tease:
        lines += ["", f"🎐 回响 · {tease}"]
    for text in await capsule.take_due(db, uid):
        lines += ["", f"⏳ 胶囊到期 · {text}"]
    return lines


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
