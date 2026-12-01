"""群模式选择：机器人进群 / 群里第一次交互时发一张卡片，由群主决定开哪套功能。

为什么单独一层：
  - 海边模块和群管模块是两套独立玩法，同一个群里同时全开容易互相抢指令；
  - 谁有权决定必须是「群主」，而互动事件（按钮回调）不带 member_role，
    所以验证走两条路：进群事件里的操作人 + 群主自己发 /模式 时记录的身份，
    两条都不成立时再查一次成员信息接口。

存储：同一个 SQLite（默认 data/seaside.db），WAL，多 worker 安全。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import aiosqlite

log = logging.getLogger("groupmode")

MODES = ("seaside", "admin", "both")

MODE_LABELS = {
    "seaside": "🌊 海边模式",
    "admin": "🛡 群管模式",
    "both": "✨ 全部开启",
}

MODE_DESCS = {
    "seaside": "只开匿名社交玩法：投瓶、捞瓶、牵绊、记忆",
    "admin": "只开群管理：禁言、入群审批、撤回、@全体",
    "both": "两套功能都开",
}

CARD_TEXT = """**🌊 本群功能模式**

我是机器人。先选一下这个群要开哪套功能，**只有群主 / 管理员能设置**：

- 🌊 海边模式：匿名社交玩法（投瓶、捞瓶、牵绊、记忆、墙）
- 🛡 群管模式：群管理（禁言、入群审批、撤回、成员、@全体）
- ✨ 全部开启：两套都用

选完随时可改：群主发送 `/模式` 重新选择。"""

DDL = """
CREATE TABLE IF NOT EXISTS group_mode(
  group_openid TEXT PRIMARY KEY,
  mode         TEXT NOT NULL,
  set_by       TEXT,
  set_at       REAL NOT NULL,
  card_sent    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mode_owner(
  group_openid TEXT PRIMARY KEY,
  owner_openid TEXT NOT NULL,
  ts           REAL NOT NULL
);
"""


class ModeStore:
    """群模式 + 已验证操作人。连接按需打开，短事务。"""

    def __init__(self, path: str) -> None:
        self.path = path

    async def _db(self) -> aiosqlite.Connection:
        db = await aiosqlite.connect(self.path)
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript(DDL)
        return db

    async def get(self, group_openid: str) -> dict[str, Any] | None:
        db = await self._db()
        try:
            cur = await db.execute(
                "SELECT * FROM group_mode WHERE group_openid=?", (group_openid,))
            row = await cur.fetchone()
            return dict(row) if row else None
        finally:
            await db.close()

    async def set_mode(self, group_openid: str, mode: str, by: str) -> None:
        db = await self._db()
        try:
            await db.execute(
                "INSERT INTO group_mode(group_openid, mode, set_by, set_at, card_sent)"
                " VALUES(?,?,?,?,1)"
                " ON CONFLICT(group_openid) DO UPDATE SET"
                "  mode=excluded.mode, set_by=excluded.set_by, set_at=excluded.set_at, card_sent=1",
                (group_openid, mode, by, time.time()))
            await db.commit()
        finally:
            await db.close()

    async def mark_card(self, group_openid: str) -> None:
        db = await self._db()
        try:
            await db.execute(
                "INSERT INTO group_mode(group_openid, mode, set_at, card_sent)"
                " VALUES(?,'',?,1)"
                " ON CONFLICT(group_openid) DO UPDATE SET card_sent=1",
                (group_openid, time.time()))
            await db.commit()
        finally:
            await db.close()

    async def card_sent(self, group_openid: str) -> bool:
        row = await self.get(group_openid)
        return bool(row and row.get("card_sent"))

    async def remember_owner(self, group_openid: str, owner_openid: str) -> None:
        if not owner_openid:
            return
        db = await self._db()
        try:
            await db.execute(
                "INSERT INTO mode_owner(group_openid, owner_openid, ts) VALUES(?,?,?)"
                " ON CONFLICT(group_openid) DO UPDATE SET"
                "  owner_openid=excluded.owner_openid, ts=excluded.ts",
                (group_openid, owner_openid, time.time()))
            await db.commit()
        finally:
            await db.close()

    async def owner_of(self, group_openid: str, ttl: float = 1800.0) -> str | None:
        db = await self._db()
        try:
            cur = await db.execute(
                "SELECT owner_openid, ts FROM mode_owner WHERE group_openid=?",
                (group_openid,))
            row = await cur.fetchone()
            if not row:
                return None
            if time.time() - float(row["ts"]) > ttl:
                return None
            return str(row["owner_openid"])
        finally:
            await db.close()


class ModeGate:
    """发模式卡、验证身份、落库。指令层的开关判断也走这里。"""

    def __init__(self, api: Any, store: ModeStore, *,
                 extra_admins: set[str] | None = None) -> None:
        self.api = api
        self.store = store
        self.extra_admins = extra_admins or set()

    # ---------- 卡片 ----------
    def _keyboard(self) -> dict[str, Any]:
        from qqgroup_admin import Button, Keyboard
        # action_type=1 才是「回调按钮」；2 是跳转链接，点下去只会被客户端当成文本
        kb = Keyboard()
        kb.row(
            Button(MODE_LABELS["seaside"], "gm:seaside", button_id="gm_seaside",
                   action_type=1),
            Button(MODE_LABELS["admin"], "gm:admin", button_id="gm_admin",
                   action_type=1),
        )
        kb.row(Button(MODE_LABELS["both"], "gm:both", button_id="gm_both",
                      action_type=1))
        return kb.build()

    async def send_card(self, group_openid: str, *,
                        respond: Any | None = None,
                        msg_id: str | None = None,
                        event_id: str | None = None) -> bool:
        """优先走框架的 responder：msg_seq 由框架统一分配，避免同一 msg_id 撞号。"""
        if respond is not None:
            try:
                if await respond(markdown={"content": CARD_TEXT}, keyboard=self._keyboard()):
                    return True
            except Exception as e:  # noqa: BLE001
                log.warning("模式卡经框架发送失败: %r", e)
        try:
            await self.api.send_buttons(
                group_openid, CARD_TEXT, self._keyboard(),
                msg_id=msg_id, event_id=event_id)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("模式卡发送失败 group=%s: %r", group_openid, e)
            # 主动推送没权限时退化成纯文本（至少把说明送到）
            try:
                await self.api.send_group_message(
                    group_openid, CARD_TEXT.replace("**", ""),
                    msg_id=msg_id, event_id=event_id)
                return True
            except Exception as e2:  # noqa: BLE001
                log.warning("模式卡纯文本也失败: %r", e2)
                return False

    # ---------- 进群 / 首次交互 ----------
    async def on_bot_added(self, group_openid: str, operator: str,
                           event_id: str = "") -> None:
        await self.store.remember_owner(group_openid, operator)
        await self.store.mark_card(group_openid)
        await self.send_card(group_openid, event_id=event_id or None)

    async def maybe_first_card(self, ev: Any, respond: Any | None = None) -> None:
        """首次交互发一次；已经设置过或发过就不再打扰。"""
        row = await self.store.get(ev.group_openid)
        if row and (row.get("mode") or row.get("card_sent")):
            return
        # 触发首次交互的人如果是群主/管理员，直接记成已验证身份，
        # 免得他点卡片时还要再查一次成员接口（那个接口可能是内邀能力）。
        if getattr(ev, "user_role", "member") in ("owner", "admin"):
            await self.store.remember_owner(ev.group_openid, ev.user_openid or "")
        await self.store.mark_card(ev.group_openid)
        await self.send_card(
            ev.group_openid, respond=respond, msg_id=ev.msg_id or None,
            event_id=None if ev.msg_id else (ev.event_id or None))

    async def request_card(self, ev: Any, respond: Any | None = None) -> None:
        """群主发 /模式：重发卡片，并记住这个已验证的身份。"""
        role = getattr(ev, "user_role", "member")
        if role not in ("owner", "admin") and (ev.user_openid or "") not in self.extra_admins:
            await self._reply(ev, "⛔ 只有群主 / 管理员能设置本群模式。", respond)
            return
        await self.store.remember_owner(ev.group_openid, ev.user_openid or "")
        await self.send_card(ev.group_openid, respond=respond,
                             msg_id=ev.msg_id or None,
                             event_id=None if ev.msg_id else (ev.event_id or None))

    # ---------- 身份验证 ----------
    async def resolve_role(self, group_openid: str, user_openid: str) -> str:
        if not user_openid:
            return ""
        if user_openid in self.extra_admins:
            return "owner"
        if await self.store.owner_of(group_openid) == user_openid:
            return "owner"
        try:
            info = await self.api.get_member_info(group_openid, user_openid)
            return str(info.get("member_role") or "")
        except Exception as e:  # noqa: BLE001
            log.info("查成员角色失败（可能未开通成员接口）: %r", e)
            return ""

    # ---------- 按钮回调 ----------
    async def handle_button(self, ev: Any, respond: Any | None = None) -> bool:
        data = ev.button_data or ""
        if not data.startswith("gm:"):
            return False
        mode = data[3:].strip()
        if mode not in MODES:
            return True

        role = await self.resolve_role(ev.group_openid, ev.user_openid or "")
        if role not in ("owner", "admin"):
            await self._reply(
                ev, "⛔ 只有群主 / 管理员能设置本群模式。\n"
                    "请群主在群里发送 /模式 来设置。", respond)
            return True

        await self.store.set_mode(ev.group_openid, mode, ev.user_openid or "")
        label = MODE_LABELS[mode]
        await self._reply(
            ev, f"✅ 已切换为「{label}」\n{MODE_DESCS[mode]}\n\n"
                "要改随时发 /模式。", respond)
        return True

    async def _reply(self, ev: Any, text: str, respond: Any | None = None) -> None:
        if respond is not None:
            try:
                if await respond(text=text):
                    return
            except Exception as e:  # noqa: BLE001
                log.warning("模式回复经框架失败: %r", e)
        try:
            if ev.event_id:
                await self.api.reply_event(ev.group_openid, ev.event_id, text)
            else:
                await self.api.send_group_message(
                    ev.group_openid, text, msg_id=ev.msg_id or None)
        except Exception as e:  # noqa: BLE001
            log.warning("模式回复失败: %r", e)

    # ---------- 指令层开关 ----------
    async def allows(self, group_openid: str, feature: str) -> bool:
        """没设置过时默认两套都开，避免升级后老群突然不能用了。"""
        row = await self.store.get(group_openid)
        mode = (row or {}).get("mode") or "both"
        if not mode:
            return True
        return mode == "both" or mode == feature

    async def mode_of(self, group_openid: str) -> str:
        row = await self.store.get(group_openid)
        return ((row or {}).get("mode") or "both")
