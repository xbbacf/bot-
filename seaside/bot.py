"""海边 · QQ 交付层：指令解析 → 业务 → 一条消息发完。

只依赖 Inbound 和 respond 回调，不直接碰 HTTP，方便离线测试。
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import random
import re
import time
from pathlib import Path

import aiosqlite

from .config import PARAMS
from .db import open_db
from .errors import SilentFail
from .identity import find_account, find_uid, register as register_account, resolve
from .models import OpenId, Uid
from . import cards, engine, images
from . import config as CFG
from .panel import (BAR, account_snapshot, render_bond_line, render_main,
                    render_main_compact, render_menu)
from .services import (activity, bond, bottle, capsule, echo_, extras, meet,
                       pending as pending_in, relation, resonance, rumor, stats, wall,
                       warmth)
from .texts import pick as pick_text, pick_for

log = logging.getLogger("seaside")

_MENTION = re.compile(r"<@!?[^>]+>")
# 名片卡是 PIL 画的，字体没有 emoji 字形，叠上去会变成方块，先去掉
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]")


def _strip_emoji(text: str) -> str:
    return _EMOJI.sub("", text).strip()


# 本次触发要顺手带出的待领事件（胶囊、灯、生日…），由 _say 统一并进第一条回复
_INBOX: contextvars.ContextVar[list[str]] = contextvars.ContextVar("seaside_inbox", default=[])

COMMANDS = {
    "我的", "海边", "菜单", "帮助",
    "投瓶", "捞瓶", "回", "回一句", "放回", "看回音",
    "牵绊", "发起绑定", "解除", "同意", "拒绝", "撤销",
    "往来", "心意", "余温", "回响",
    "时间胶囊", "我的海", "上墙", "祝愿", "墙", "海图", "榜单",
    "失物", "瓶迹", "相识记录", "旧事", "倒影", "感谢",
    "风声", "海况", "海规", "匿名", "低潮", "改名", "简介",
    "我的数据", "注销", "设置", "按钮测试", "bttest",
    # v2 新增
    "时空", "仪式", "共写", "自我", "近海", "远海", "盲盒", "潜",
    "接力", "海葬", "生日", "心情", "只投", "只捞", "都行", "我的潮汐",
    "点灯", "看灯", "合写", "提议", "我守", "海况",
}
# 群里说这些词不会被当成闲聊：无斜杠也认（都是不会出现在正常句子开头的词）
BARE_SAFE = {"我的", "海边", "菜单", "帮助", "按钮测试", "看回音", "牵绊",
             "余温", "风声", "海况", "捞瓶", "放回", "我的数据", "心意",
             "回响", "榜单", "海图", "海规", "墙", "我的海", "设置",
             "瓶迹", "相识记录", "旧事", "倒影", "时空", "仪式", "共写",
             "自我", "看灯", "我的潮汐", "点灯", "海葬"}
# 带参数的命令：群里必须用 / 开头，免得聊天里被误触发
WITH_ARGS = {"投瓶", "回", "回一句", "发起绑定", "往来", "解除", "同意",
             "拒绝", "撤销", "时间胶囊", "上墙", "祝愿", "改名", "简介",
             "注销", "失物", "感谢", "近海", "远海", "盲盒", "潜", "接力",
             "生日", "心情", "只投", "只捞", "都行", "合写", "提议", "我守"}

HELP = (
    "📖 海边 · 指令\n"
    "一级用按钮：漂流瓶 / 关系 / 记忆 / 群体 / 我\n"
    "────────────\n"
    "🍾 /投瓶 内容 ｜ /捞瓶 ｜ /回 内容 ｜ /看回音 ｜ /瓶迹\n"
    "🪢 /牵绊 ｜ /发起绑定 #名片 ｜ /同意 ｜ /拒绝 ｜ /解除 ｜ /撤销\n"
    "🤝 /往来 问候 #名片 ｜ /心意 [#名片] ｜ /余温 ｜ /相识记录\n"
    "🎐 /回响 ｜ /旧事 ｜ /倒影 ｜ /时间胶囊 7 内容\n"
    "🌊 /风声 ｜ /海况 ｜ /海图 ｜ /榜单 ｜ /海规\n"
    "🧱 /上墙 内容 ｜ /祝愿 内容 ｜ /感谢 内容 ｜ /失物 内容 ｜ /墙\n"
    "🪪 /改名 ｜ /简介 ｜ /匿名 ｜ /低潮 ｜ /我的海 ｜ /我的数据 ｜ /注销 确认"
)


def _clean(text: str) -> str:
    t = _MENTION.sub("", text or "")
    t = t.replace("／", "/").strip()
    return t


def _button(idx: int, label: str, data: str, style: int = 1, action_type: int = 1) -> dict:
    # 按钮 id 按官方示例用短序号（b0/b1…），同一条消息内唯一即可
    return {
        "id": f"b{idx}",
        "render_data": {"label": label[:8], "visited_label": label[:8], "style": style},
        "action": {
            "type": action_type,
            "data": data[:64],
            # 官档必填：0=指定用户 1=仅管理者 2=所有人。不传默认仅管理者 → 普通用户点了报「无权限操作」
            "permission": {"type": 2},
            "unsupport_tips": "请升级 QQ 客户端",
        },
    }


def keyboard(rows: list) -> dict:
    """rows: [[(按钮文字, 数据[, 动作类型]), ...], ...]

    动作类型：1=回调按钮（点了我方收到 INTERACTION_CREATE）
              2=指令按钮（点了客户端直接把 data 当文字发出去）
    """
    out = []
    idx = 0
    for row in rows:
        buttons = []
        for item in row:
            lbl, data = item[0], item[1]
            atype = item[2] if len(item) > 2 else 1
            buttons.append(_button(idx, lbl, data, action_type=atype))
            idx += 1
        out.append({"buttons": buttons})
    return {"content": {"rows": out}}


class Seaside:
    """海边模块。懒加载数据库，不影响主工程启动与既有测试。"""

    def __init__(self, db_path: str | Path = "data/seaside.db") -> None:
        self.db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        # 同一条消息可能同时被 AT 事件和全量事件推两次：5 秒内同人同内容只算一次
        self._recent: dict[tuple, float] = {}
        self._dedup_window = 5.0
        # 有没有「待输入」的标记文件：没有就不必为每句闲聊去开数据库
        p = Path(str(db_path))
        self._pending_flag = None if str(p) == ":memory:" else p.parent / ".pending"

    async def db(self) -> aiosqlite.Connection:
        if self._db is None:
            async with self._lock:
                if self._db is None:
                    self._db = await open_db(self.db_path)
                    log.info("海边数据库就绪：%s", self.db_path)
        return self._db

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    # ---------------- 入口 ----------------
    def _is_duplicate(self, ev) -> bool:
        if ev.kind not in ("group", "c2c") or not ev.content:
            return False
        key = (ev.user_openid, ev.group_openid, ev.content.strip())
        t = time.time()
        prev = self._recent.get(key)
        # 只有「同一句话由不同事件类型推来」（AT + 全量）才算重复；
        # 同一类型下用户连发两次是真实重复操作（比如快速切换 /匿名），不能吞。
        if prev and prev[0] != ev.type and t - prev[1] < self._dedup_window:
            return True
        if len(self._recent) > 512:
            for k, (etype, ts) in list(self._recent.items()):
                if t - ts > self._dedup_window:
                    self._recent.pop(k, None)
        self._recent[key] = (ev.type, t)
        return False

    async def _bump_activity(self, ev) -> None:
        if ev.kind == "group" and ev.group_openid:
            db = await self.db()
            await activity.bump(db, ev.group_openid)

    async def handle(self, ev, respond) -> bool:
        """返回 True 表示这条事件由海边消费（已回或按规则静默）。"""
        try:
            if self._is_duplicate(ev):
                return False
            await self._settle(ev)
            if ev.kind == "interaction":
                data = ev.button_data or ""
                if not data.startswith("sea:"):
                    return False
                await self._on_button(ev, data, respond)
                return True

            raw = _clean(ev.content or "")
            if not raw:
                return False

            # 点了按钮正在等输入：下一条普通消息就是答案（斜杠指令除外）
            if not raw.startswith("/") and self._maybe_waiting():
                db = await self.db()
                key = self._pending_key(ev)
                waiting = await pending_in.get_pending(db, key)
                if waiting:
                    await pending_in.clear_pending(db, key)
                    await self._apply_input(ev, db, waiting, raw, respond)
                    return True

            explicit = raw.startswith("/")
            body = raw[1:].strip() if explicit else raw
            name, _, rest = body.partition(" ")
            name = name.strip()

            # 群里没有 @ 也没有斜杠的全量消息：只认安全词，其余当闲聊计数
            is_at_or_c2c = ev.kind == "c2c" or ev.type == "GROUP_AT_MESSAGE_CREATE"
            if not explicit and not is_at_or_c2c and name not in BARE_SAFE:
                await self._bump_activity(ev)
                return False

            # 彩蛋口令：群里直接说这几个词，会得到一句海的回应
            if not explicit and raw in CFG.EASTER_EGGS:
                await self._say(ev, respond, f"🌊 {CFG.EASTER_EGGS[raw]}", back=False)
                return True

            if name not in COMMANDS:
                await self._bump_activity(ev)
                return False
            if name in WITH_ARGS and not explicit and not is_at_or_c2c:
                await self._bump_activity(ev)
                return False

            await self._on_command(ev, name, rest.strip(), respond)
            return True
        except SilentFail:
            return True                      # 静默失败：不回复任何内容
        except Exception:  # noqa: BLE001
            log.exception("海边处理失败")
            return True

    async def _settle(self, ev) -> None:
        """每次主动触发先结算到期事件（不推送），取到的待领消息随本次回复带出。"""
        if ev is None or not ev.user_openid:
            return
        db = await self.db()
        uid = await find_uid(db, OpenId(ev.user_openid), self._source(ev))
        if uid is None:
            return
        try:
            await engine.settle(db, uid)
            lines = await engine.drain(db, uid, 2)
        except Exception:                       # noqa: BLE001
            log.exception("待领事件结算失败")
            return
        if lines:
            _INBOX.set(lines)

    def _maybe_waiting(self) -> bool:
        """标记文件存在且在有效期内，才值得去查库。"""
        flag = self._pending_flag
        if flag is None:
            return True
        try:
            return flag.exists() and (time.time() - flag.stat().st_mtime) < pending_in.TTL
        except OSError:
            return False

    def _arm_pending(self) -> None:
        flag = self._pending_flag
        if flag is not None:
            try:
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.touch()
            except OSError:
                log.warning("待输入标记写入失败：%s", flag)

    def _pending_key(self, ev) -> str:
        return f"{ev.user_openid or ''}:{self._source(ev)}"

    async def _apply_input(self, ev, db, waiting, text: str, respond) -> None:
        """把用户直接输入的内容，落到刚才点的那个功能上。"""
        action, params = waiting

        if action == "reg_name":
            name = text.strip()
            if not name or len(name) > 12:
                await self._say(ev, respond, "✏ 名字 1~12 个字，再发一次。", back=False)
                await pending_in.set_pending(db, self._pending_key(ev), "reg_name")
                self._arm_pending()
                return
            uid = await register_account(db, OpenId(ev.user_openid or ""),
                                         self._source(ev), name)
            await self._say(
                ev, respond,
                f"🎉 注册好了。\n{BAR}\n🪪 {uid}  {name}\n"
                "这张名片号固定了，以后回来还是它。",
                [[("🌊 打开菜单", "sea:menu", 1), ("🪪 我的名片", "sea:me", 1)]], back=False)
            return

        _, uid = await self._me(ev)

        if action in ("cast", "castnear", "castfar", "castblind"):
            if await extras.get_only(db, uid) == "scoop":
                await self._say(ev, respond, "你现在是「只捞不投」，先发 /都行 再投。", back=False)
                return
            space = "far" if action == "castfar" else "near"
            got = await bottle.cast(db, uid, text, space=space,
                                    blind=action == "castblind",
                                    group_id=ev.group_openid or "")
            tip = {"waiting": "远海，等下一场潮才漂出去。",
                   "sealed": "封好了。"}.get(got.get("status", ""), "它已经下海了。")
            await self._say(ev, respond, f"🍾 {tip}\n🌙 {pick_text('mood')}",
                            [[("🍾再投一句", "sea:input:cast", 1), ("🎣去捞瓶", "sea:pick", 1)]])
        elif action == "relay":
            bid = await bottle.current_pick(db, uid)
            if not bid:
                await self._say(ev, respond, "你手里没有捞到的瓶子，先 /捞瓶 吧。", back=False)
                return
            chain = await bottle.relay(db, uid, bid, text)
            await self._say(ev, respond, f"🌀 你续上了第 {chain} 棒，瓶子继续漂。")
        elif action == "cowrite":
            n = await extras.cowrite_add(db, ev.group_openid or "c2c", uid, text)
            if n == 0:
                await self._say(ev, respond, "🤝 三个人凑成了一段，已经变成风声漂出去了。")
            else:
                await self._say(ev, respond, f"🤝 记下了，还差 {3 - n} 个人。")
        elif action == "birthday":
            if not re.fullmatch(r"\d{1,2}-\d{1,2}", text.strip()):
                await self._say(ev, respond, "格式不对，再发一次（月-日，如 03-14）。", back=False)
                await pending_in.set_pending(db, self._pending_key(ev), "birthday")
                self._arm_pending()
                return
            month, day = (int(x) for x in text.strip().split("-"))
            await db.execute("UPDATE account SET birthday=? WHERE uid=?",
                             (f"{month:02d}-{day:02d}", uid))
            await db.commit()
            await self._say(ev, respond, "🎂 记下了。那天你回来，海会记得。")
        elif action == "reply":
            bid = await bottle.current_pick(db, uid)
            if not bid:
                await self._say(ev, respond, f"🎣 {pick_for('empty', ('捞', '瓶'))}", back=False)
                return
            await bottle.reply(db, uid, bid, text)
            await self._say(ev, respond, "📮 回音已经放进对方的口袋。它会在对方回来时被发现。")
        elif action == "rename":
            if not text or len(text) > 12:
                await self._say(ev, respond, "✏ 名字 1~12 个字，再发一次。", back=False)
                await pending_in.set_pending(db, self._pending_key(ev), "rename")
                self._arm_pending()
                return
            await db.execute("UPDATE account SET name=? WHERE uid=?", (text, uid))
            await db.commit()
            await self._say(ev, respond, f"✏ 以后你就叫「{text}」了。")
        elif action == "bio":
            if not text or len(text) > 30:
                await self._say(ev, respond, "📝 简介 1~30 个字，再发一次。", back=False)
                await pending_in.set_pending(db, self._pending_key(ev), "bio")
                self._arm_pending()
                return
            await db.execute("UPDATE account SET bio=? WHERE uid=?", (text, uid))
            await db.commit()
            await self._say(ev, respond, "📝 写好了。下次打开名片就能看见。")
        elif action == "capsule":
            days = int(params or 7)
            due = await capsule.create(db, uid, days, text)
            import datetime as _dt
            when = _dt.datetime.fromtimestamp(due).strftime("%m月%d日")
            await self._say(ev, respond, f"⏳ 胶囊封好了，{when}之后回到海边，它会自己出现。")
        elif action in ("wall", "wish", "thanks", "lost"):
            kind = {"wall": "wall", "wish": "wish", "thanks": "thanks", "lost": "lost"}[action]
            await wall.post(db, uid, kind, text)
            where = {"wall": "悄悄话墙", "wish": "祝愿墙", "thanks": "感谢墙", "lost": "失物栏"}[action]
            await self._say(ev, respond, f"✨ 已经贴上{where}了，没有人知道是你。")
        elif action == "bind":
            target = text.strip().upper()
            if not target.startswith("#"):
                target = "#" + target
            if not await find_account(db, target):
                await self._say(ev, respond, "✉ 海图上找不到这张名片，再输一次。", back=False)
                await pending_in.set_pending(db, self._pending_key(ev), "bind")
                self._arm_pending()
                return
            await bond.request_bond(db, uid, Uid(target), params or "知己")
            await self._say(ev, respond, f"✉ 已经向 {target} 递出「{params or '知己'}」的申请。")

    # ---------------- 身份 ----------------
    @staticmethod
    def _source(ev) -> str:
        """身份作用域：私聊一律 c2c，群聊按群隔离。

        关键：按钮点击是 kind=interaction，不能只看 kind ——
        群里的按钮带 group_openid，单聊的按钮没有，靠它区分。
        否则同一个人点按钮和发文字会被识别成两个名片。
        """
        if ev.kind == "group":
            return f"group:{ev.group_openid or 'unknown'}"
        if ev.kind == "interaction" and ev.group_openid:
            return f"group:{ev.group_openid}"
        return "c2c"

    async def _me(self, ev) -> tuple[aiosqlite.Connection, Uid]:
        db = await self.db()
        openid = ev.user_openid or ""
        if not openid:
            raise SilentFail()
        uid = await find_uid(db, OpenId(openid), self._source(ev))
        if uid is None:
            raise SilentFail()          # 未注册：入口已拦住，正常不会走到这
        await meet.touch(db, ev.group_openid or "c2c", uid)
        return db, uid

    # ---------------- 指令 ----------------
    async def _on_command(self, ev, cmd: str, rest: str, respond) -> None:
        if cmd not in ("帮助", "按钮测试"):
            _db, uid = await self._registered_uid(ev)
            if uid is None:
                await self._say(ev, respond, *self._register_panel(), back=False)
                return

        if cmd == "帮助":
            await self._say(ev, respond, HELP)
            return

        if cmd in ("我的", "海边"):
            db, uid = await self._me(ev)
            text, rows = await self._panel_main(db, uid, ev)
            await self._say(ev, respond, text, rows, back=False)
            return

        if cmd == "菜单":
            db, uid = await self._me(ev)
            text, rows = await self._panel_menu(db, uid)
            await self._say(ev, respond, text, rows, back=False)
            return

        if cmd == "设置":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat("set", db, uid, ev))
            return

        if cmd in ("按钮测试", "bttest"):
            await self._say(
                ev, respond,
                "▍按钮诊断\n先点第 1 个（指令按钮），再点第 2 个（回调按钮）。",
                [[("① 指令按钮", "/我的", 2)], [("② 回调按钮", "sea:me", 1)]])
            return

        # ---- 漂流瓶 ----
        if cmd == "投瓶":
            if not rest:
                await self._say(ev, respond, "把想说的话跟在 /投瓶 后面，比如：/投瓶 今晚的海很安静")
                return
            db, uid = await self._me(ev)
            got = await bottle.cast(db, uid, rest, group_id=ev.group_openid or "")
            await self._say(ev, respond, f"🍾 它已经下海了。\n🌙 {pick_text('mood')}",
                            [[("🍾再投一句", "sea:input:cast", 1), ("🎣去捞瓶", "sea:pick", 1)]])
            return

        if cmd == "捞瓶":
            db, uid = await self._me(ev)
            if await extras.get_only(db, uid) == "cast":
                await self._say(ev, respond, "你现在是「只投不捞」，先发 /都行 再捞。", back=False)
                return
            got = await bottle.pick(db, uid, ev.group_openid or "")
            if not got:
                await self._say(ev, respond, f"🎣 {pick_for('empty', ('海面','海里','捞','瓶'))}", back=False)
                return
            head = "🎐 旧句重逢，你捞回了自己很久以前写的：" if got.get("reunion") else "🎣 你捞到一句话："
            kb = None if got.get("reunion") else [[("✍回一句", "sea:input:reply", 1), ("🌊放回", "sea:putback", 1)]]
            await self._say(ev, respond, f"{head}\n\n📜 「{got['content']}」\n\n🌙 {pick_text('mood')}",
                            kb, img="pick")
            return

        if cmd in ("回", "回一句"):
            if not rest:
                await self._say(ev, respond, "把回的话跟在 /回 后面，比如：/回 有，我也睡不着")
                return
            db, uid = await self._me(ev)
            bid = await bottle.current_pick(db, uid)
            if not bid:
                await self._say(ev, respond, "你现在手里没有捞到的瓶子，先 /捞瓶 吧。")
                return
            await bottle.reply(db, uid, bid, rest)
            await self._say(ev, respond, "回音已经放进对方的口袋。它不会追着人跑，只会在对方回来时被发现。")
            return

        if cmd == "放回":
            db, uid = await self._me(ev)
            bid = await bottle.current_pick(db, uid)
            if not bid:
                await self._say(ev, respond, "你手里没有瓶子。")
                return
            await bottle.put_back(db, uid, bid)
            await self._say(ev, respond, "你把它放回了海里。它可能会被下一次潮水带走。")
            return

        if cmd == "看回音":
            db, uid = await self._me(ev)
            rows = await echo_.unread(db, uid)
            if not rows:
                await self._say(ev, respond, f"📮 {pick_for('empty', ('回音','回应'))}", back=False)
                return
            lines = ["📮 有人回了你的话", ""]
            buttons = []
            for eid, content, _ts in rows:
                lines.append(f"「{content}」")
                buttons.append([("相识", f"sea:know:{eid[:8]}")])
            await echo_.mark_read(db, [r[0] for r in rows])
            await self._say(ev, respond, "\n".join(lines), buttons, img="echo")
            return

        # ---- 关系 ----
        if cmd == "牵绊":
            db, uid = await self._me(ev)
            rows = await bond.list_bonds(db, uid, ("active", "pending", "dissolving"))
            if not rows:
                await self._say(ev, respond, f"🪢 {pick_for('empty', ('牵绊','认识','绑定'))}", back=False)
                return
            lines = ["🪢 你的牵绊", ""]
            buttons: list[list[tuple]] = []
            for row in rows:
                lines.append(f"[{row[0][:8]}] " + await render_bond_line(db, uid, row))
                bid = row[0][:8]
                if row[4] == "pending":
                    buttons.append([("同意", f"sea:bok:{bid}"), ("拒绝", f"sea:bno:{bid}")])
                elif row[4] == "active":
                    buttons.append([("解除", f"sea:bdis:{bid}")])
                elif row[4] == "dissolving":
                    buttons.append([("撤销解除", f"sea:bundo:{bid}")])
            await self._say(ev, respond, "\n".join(lines), buttons[:4], img="bond")
            return

        if cmd == "发起绑定":
            parts = rest.split()
            if not parts:
                await self._say(ev, respond, "用法：/发起绑定 #A8F3K ［知己|搭档|宿敌|引路人］")
                return
            target = parts[0].upper()
            if not target.startswith("#"):
                target = "#" + target
            kind = parts[1] if len(parts) > 1 and parts[1] in bond.BOND_TYPES else "知己"
            db, uid = await self._me(ev)
            if not await find_account(db, target):
                await self._say(ev, respond, "海图上找不到这张名片。")
                return
            await bond.request_bond(db, uid, Uid(target), kind)
            await self._say(ev, respond, f"已经向 {target} 递出「{kind}」的申请。对方下次打开海边时能看见。")
            return

        if cmd in ("同意", "拒绝", "解除", "撤销"):
            db, uid = await self._me(ev)
            bid = await self._resolve_bond(db, uid, rest)
            if not bid:
                await self._say(ev, respond, "找不到这段牵绊，先发 /牵绊 看看编号。")
                return
            if cmd == "同意":
                await bond.accept_bond(db, bid, uid)
                await self._say(ev, respond, "牵绊已成立。")
            elif cmd == "拒绝":
                await bond.reject_bond(db, bid, uid)
                await self._say(ev, respond, "你拒绝了这条申请。对方不会掉任何东西。")
            elif cmd == "解除":
                await bond.dissolve_bond(db, bid, uid)
                await self._say(ev, respond, "解除已发起，7 天后生效。这段时间里你还可以 /撤销。")
            else:
                await bond.undo_dissolve(db, bid, uid)
                await self._say(ev, respond, "撤销了，牵绊还在。")
            return

        if cmd == "往来":
            parts = rest.split()
            if not parts:
                await self._say(ev, respond, "用法：/往来 问候 #A8F3K（问候/赠礼/邀约/致意）")
                return
            kind = "问候"
            if parts[0] in relation.ACTS:
                kind, parts = parts[0], parts[1:]
            if not parts:
                await self._say(ev, respond, "要发给谁？用法：/往来 问候 #A8F3K")
                return
            target = parts[0].upper()
            if not target.startswith("#"):
                target = "#" + target
            db, uid = await self._me(ev)
            if not await find_account(db, target):
                await self._say(ev, respond, "海图上找不到这张名片。")
                return
            val = await relation.act(db, uid, Uid(target), kind)
            await self._say(ev, respond, f"你向 {target} {kind}了。\n对方对你的心意：{val}/100")
            return

        if cmd == "心意":
            db, uid = await self._me(ev)
            if rest:
                target = rest.split()[0].upper()
                if not target.startswith("#"):
                    target = "#" + target
                if not await find_account(db, target):
                    await self._say(ev, respond, "海图上找不到这张名片。")
                    return
                val = await relation.affinity_between(db, uid, Uid(target))
                await self._say(ev, respond, f"你对 {target} 的心意：{val}/100")
                return
            cur = await db.execute(
                "SELECT to_uid, affinity FROM relation WHERE from_uid=? AND affinity>0 "
                "ORDER BY affinity DESC LIMIT 10", (uid,))
            rows = list(await cur.fetchall())
            if not rows:
                await self._say(ev, respond, "你还没有对谁留心。发 /往来 问候 #名片号 试试。")
                return
            lines = ["💗 你留心的人", ""] + [f"{t}  {v}/100" for t, v in rows] + ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines))
            return

        if cmd == "回响":
            db, uid = await self._me(ev)
            line = await resonance.recall(db, uid)
            if not line:
                await self._say(ev, respond, "你的旧事还很轻，海翻不出什么。")
                return
            await self._say(ev, respond, f"🎐 回响\n{line}\n\n🌙 {pick_text('mood')}")
            return

        if cmd == "余温":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_warmth(db, uid))
            return

        # ---- 玩法 ----
        if cmd == "时间胶囊":
            parts = rest.split(maxsplit=1)
            if len(parts) < 2 or not parts[0].isdigit():
                await self._say(ev, respond, "用法：/时间胶囊 7 想说给未来的话（只能 3/7/30 天）")
                return
            days = int(parts[0])
            db, uid = await self._me(ev)
            due = await capsule.create(db, uid, days, parts[1])
            import datetime as _dt
            when = _dt.datetime.fromtimestamp(due).strftime("%m月%d日")
            await self._say(ev, respond, f"胶囊封好了，{when}之后回到海边，它会自己出现。")
            return

        if cmd == "我的海":
            db, uid = await self._me(ev)
            st = await stats.my_stats(db, uid)
            await self._say(
                ev, respond,
                f"🌊 我的海\n🍾 投出去的瓶 · {st['cast']} 个\n🪢 牵绊 · {st['bonds']} 段\n"
                f"📮 收到的回音 · {st['echoes']} 封\n🔥 余温 · {st['warmth']} 段\n"
                f"⏳ 没到期的胶囊 · {st['capsules']} 个\n🧱 墙上的话 · {st['wall']} 条\n\n"
                f"🌙 {pick_text('mood')}")
            return

        if cmd in ("上墙", "祝愿"):
            if not rest:
                await self._say(ev, respond, f"用法：/{cmd} 一句话（50 字以内）")
                return
            db, uid = await self._me(ev)
            kind = "wall" if cmd == "上墙" else "wish"
            await wall.post(db, uid, kind, rest)
            where = "悄悄话墙" if cmd == "上墙" else "祝愿墙"
            await self._say(ev, respond, f"已经贴上{where}了，没有人知道是你。")
            return

        if cmd == "墙":
            db, _uid = await self._me(ev)
            rows = await wall.recent(db, limit=10)
            if not rows:
                await self._say(ev, respond, f"🧱 {pick_for('empty', ('墙','悄悄话','许愿','愿望'))}", back=False)
                return
            label = {"wall": "悄悄话", "wish": "祝愿", "thanks": "感谢", "lost": "失物"}
            lines = ["🧱 墙", ""] + [f"[{label.get(k, k)}] {c}" for k, c, _t in rows] + ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines))
            return

        if cmd == "海图":
            db, _uid = await self._me(ev)
            gid = ev.group_openid
            m = await stats.group_map(db, gid) if gid else await stats.group_map(db, "")
            await self._say(
                ev, respond,
                f"🗺 海图\n🪪 岛上的名片 · {m['people']} 张\n🍾 海里的瓶 · {m['bottles']} 个\n"
                f"🪢 牵绊 · {m['bonds']} 段\n📮 回音 · {m['echoes']} 封\n"
                f"🧱 墙上的话 · {m['wall']} 条\n💬 今天说出口 · {m['today_messages']} 句\n\n"
                f"🌙 {pick_text('mood')}", img="map")
            return

        if cmd == "榜单":
            db, _uid = await self._me(ev)
            bonds = await stats.top_bonds(db)
            reps = await relation.top_reputation(db)
            lines = ["🏆 榜单", ""]
            if bonds:
                lines.append("牵绊榜")
                for i, (a, b, aff) in enumerate(bonds, 1):
                    lines.append(f"{i}. {a} × {b}  {stats.tier_name(aff)}（{aff}）")
            if reps:
                lines += ["", "人气榜"]
                for i, (u, n) in enumerate(reps, 1):
                    lines.append(f"{i}. {u}  被 {n} 人记着")
            if not bonds and not reps:
                lines.append("榜上还没有人。")
            lines += ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines), img="group")
            return

        if cmd == "海规":
            await self._say(ev, respond, self._rules_text())
            return

        if cmd == "风声":
            db, _uid = await self._me(ev)
            line = await rumor.whisper(db, chance=1.0)
            await self._say(ev, respond, f"🌬 风声\n{line}\n\n🌙 {pick_text('mood')}")
            return

        if cmd == "失物":
            if not rest:
                await self._say(ev, respond, "用法：/失物 捡到/丢了什么")
                return
            db, uid = await self._me(ev)
            await wall.post(db, uid, "lost", rest)
            await self._say(ev, respond, "已经贴在失物栏了。捡到的人会看见，但不知道是谁丢的。")
            return

        if cmd == "瓶迹":
            db, uid = await self._me(ev)
            st = await stats.my_stats(db, uid)
            await self._say(
                ev, respond,
                f"🍾 瓶迹\n投出去的瓶 · {st['cast']} 个\n🎣 被人捞起 · {st['picked']} 次\n"
                f"✍ 收到回应 · {st['replied']} 个\n📮 收回的回音 · {st['echoes']} 封")
            return

        if cmd == "相识记录":
            db, uid = await self._me(ev)
            rows = await bond.list_bonds(db, uid, ("active", "ended", "expired", "dissolving"))
            if not rows:
                await self._say(ev, respond, "你还没有和谁相识。")
                return
            label = {"active": "还在", "ended": "已结束", "expired": "没回音", "dissolving": "解除中"}
            lines = ["📜 相识记录", ""]
            for row in rows:
                other = row[2] if row[1] == uid else row[1]
                lines.append(f"{other} · {row[3]} · {label.get(row[4], row[4])}")
            await self._say(ev, respond, "\n".join(lines))
            return

        if cmd == "旧事":
            db, uid = await self._me(ev)
            rows = await resonance.older_list(db, uid)
            if not rows:
                await self._say(ev, respond, f"🗂 {pick_for('empty', ('旧事', '刚开始'))}", back=False)
                return
            lines = ["🗂 旧事", ""] + [f"· {d}" for d in rows] + ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines))
            return

        if cmd == "倒影":
            db, uid = await self._me(ev)
            acc = await find_account(db, uid)
            title = (acc.title if acc else "") or "还没有被定义"
            composed = await resonance.compose_older(db, uid)
            text = (f"🎭 倒影\n{BAR}\n称号 · {title}\n\n"
                    "称号由别人的行为生成，你自己改不了。\n收到的往来越多，它就越像你。")
            if composed:
                text += f"\n\n🎐 {composed}"
            await self._say(ev, respond, text)
            return

        if cmd == "感谢":
            if not rest:
                await self._say(ev, respond, "用法：/感谢 想谢的人或事")
                return
            db, uid = await self._me(ev)
            await wall.post(db, uid, "thanks", rest)
            await self._say(ev, respond, f"✨ 感谢已经贴上墙了，没有人知道是你。")
            return

        if cmd == "海况":
            lines = ["🌤 海况", BAR, engine.state_line()]
            moon = engine.moon_phase(time.time())
            if moon != "新月":
                lines.append(f"🌙 月相 · {moon}")
            if engine.is_deep_night(time.time()):
                lines.append("🌫 现在是雾夜，捞到的话暂时没有来处。")
            if ev.kind == "group" and ev.group_openid:
                db = await self.db()
                n = await activity.today_count(db, ev.group_openid)
                lines.append(f"💬 今天这个群说出口的话：{n} 句")
            lines += ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines), img="group")
            return

        # ---- v2：时空 / 仪式 / 共写 / 自我 ----
        if cmd == "时空":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat("time", db, uid, ev))
            return
        if cmd == "仪式":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat("rite", db, uid, ev))
            return
        if cmd == "共写":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat("co", db, uid, ev))
            return
        if cmd == "自我":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat("self", db, uid, ev))
            return

        if cmd in ("近海", "远海", "盲盒"):
            if not rest:
                where = {"近海": "这个群", "远海": "所有群", "盲盒": "随机的海"}[cmd]
                await self._say(ev, respond, f"🍾 想投去{where}的话，跟在 /{cmd} 后面发过来。",
                                back=False)
                return
            db, uid = await self._me(ev)
            if await extras.get_only(db, uid) == "scoop":
                await self._say(ev, respond, "你现在是「只捞不投」，先发 /都行 再投。", back=False)
                return
            got = await bottle.cast(
                db, uid, rest, space="far" if cmd == "远海" else "near",
                blind=cmd == "盲盒", group_id=ev.group_openid or "")
            when = ""
            if got["space"] == "far":
                when = "远海，等下一场潮才会漂出去。"
            else:
                when = "已经在近海了。"
            tail = "🌊 深海的一句，捞的人要主动潜下来。" if got["depth"] == "deep" else ""
            await self._say(ev, respond,
                            f"🍾 它下海了。{when}\n{tail}\n🌙 {pick_text('mood')}".replace("\n\n", "\n"),
                            [[("🍾再投一句", "sea:input:cast", 1), ("🎣去捞瓶", "sea:pick", 1)]])
            return

        if cmd == "潜":
            db, uid = await self._me(ev)
            if await extras.get_only(db, uid) == "cast":
                await self._say(ev, respond, "你现在是「只投不捞」，先发 /都行 再捞。", back=False)
                return
            got = await bottle.pick(db, uid, ev.group_openid or "", deep=True)
            if not got:
                await self._say(ev, respond, f"🌊 {pick_for('empty', ('深海', '捞', '瓶'))}",
                                back=False)
                return
            kb = [[("✍回一句", "sea:input:reply", 1), ("🌀接力", "sea:input:relay", 1)],
                  [("🌊放回", "sea:putback", 1)]]
            await self._say(ev, respond,
                            f"🌊 你潜下去了。\n\n📜 「{got['content']}」\n\n🌙 {pick_text('mood')}",
                            kb, img="pick")
            return

        if cmd == "接力":
            if not rest:
                await self._say(ev, respond, "把想续上的那句跟在 /接力 后面。", back=False)
                return
            db, uid = await self._me(ev)
            bid = await bottle.current_pick(db, uid)
            if not bid:
                await self._say(ev, respond, "你手里没有捞到的瓶子，先 /捞瓶 吧。", back=False)
                return
            chain = await bottle.relay(db, uid, bid, rest)
            await self._say(ev, respond, f"🌀 你续上了第 {chain} 棒，瓶子继续漂。")
            return

        if cmd == "海葬":
            db, uid = await self._me(ev)
            rows = await bottle.my_tide(db, uid, 5)
            if not rows:
                await self._say(ev, respond, f"🌊 {pick_for('empty', ('海', '瓶'))}", back=False)
                return
            lines = ["⚰️ 海葬旧句", BAR, "选一句让它沉下去，之后谁也捞不到。", ""]
            buttons = []
            for bid, content, _ts, _st, _sp, _ch in rows:
                lines.append(f"「{content[:16]}」")
                buttons.append([(f"沉掉「{content[:6]}」", f"sea:bury:{bid[:12]}", 1)])
            await self._say(ev, respond, "\n".join(lines), buttons[:4])
            return

        if cmd == "生日":
            if not re.fullmatch(r"\d{1,2}-\d{1,2}", rest.strip()):
                await self._say(ev, respond, "格式：/生日 03-14（月-日）。", back=False)
                return
            db, uid = await self._me(ev)
            month, day = (int(x) for x in rest.split("-"))
            if not (1 <= month <= 12 and 1 <= day <= 31):
                await self._say(ev, respond, "这个日期不对，再发一次。", back=False)
                return
            await db.execute("UPDATE account SET birthday=? WHERE uid=?",
                             (f"{month:02d}-{day:02d}", uid))
            await db.commit()
            await self._say(ev, respond, "🎂 记下了。那天你回来，海会记得。")
            return

        if cmd == "心情":
            db, uid = await self._me(ev)
            if not rest:
                await self._say(ev, respond, "心情：/心情 晴 或 雾 或 雨。只影响今天的配图，不留档。")
                return
            try:
                mood = await extras.set_mood(db, uid, rest.strip())
            except SilentFail:
                await self._say(ev, respond, "只有 晴 / 雾 / 雨 三种。", back=False)
                return
            await self._say(ev, respond, f"🌤 今天是「{mood}」的天。")
            return

        if cmd in ("只投", "只捞", "都行"):
            db, uid = await self._me(ev)
            mode = {"只投": "cast", "只捞": "scoop", "都行": ""}[cmd]
            await extras.set_only(db, uid, mode)
            tip = {"cast": "这段时间只投不捞，海面会很安静。",
                   "scoop": "这段时间只捞不投，别人的话会来找你。",
                   "": "都放开了，想投就投，想捞就捞。"}[mode]
            await self._say(ev, respond, f"🌗 {tip}")
            return

        if cmd == "我的潮汐":
            db, uid = await self._me(ev)
            rows = await bottle.my_tide(db, uid, 8)
            if not rows:
                await self._say(ev, respond, f"🌊 {pick_for('empty', ('我', '潮汐'))}", back=False)
                return
            lines = ["🌊 我的潮汐", BAR]
            for _bid, content, ts0, st, sp, ch in rows:
                when = time.strftime("%m-%d %H:%M", time.localtime(ts0))
                tag = {"waiting": "等潮", "floating": "在海里", "sealed": "封着",
                       "buried": "已海葬"}.get(st, "在海里")
                lines.append(f"{when} · {tag}「{content[:14]}」")
            lines += ["", f"🌙 {pick_text('mood')}"]
            await self._say(ev, respond, "\n".join(lines))
            return

        if cmd == "点灯":
            db, uid = await self._me(ev)
            if rest.strip():
                target = rest.split()[0].upper()
                if not target.startswith("#"):
                    target = "#" + target
                if not await find_account(db, target):
                    await self._say(ev, respond, "海图上找不到这张名片。", back=False)
                    return
                try:
                    await extras.give_lamp(db, ev.group_openid or "", uid, Uid(target))
                except SilentFail:
                    await self._say(ev, respond, "这盏灯点不了。", back=False)
                    return
                await self._say(ev, respond, "🏮 灯点上了。对方回来时只会知道「今晚有盏灯为你亮着」。")
                return
            people = await meet.recent(db, ev.group_openid or "c2c", uid, 4)
            if not people:
                await self._say(ev, respond, f"🏮 {pick_for('empty', ('人', '认识'))}", back=False)
                return
            rows = [[(f"🏮{pid[-4:]}", f"sea:lamp:{pid}", 1)] for pid in people]
            await self._say(ev, respond,
                            f"🏮 点一盏灯\n{BAR}\n只告诉对方「今晚有盏灯为你亮着」，不说是谁。",
                            rows)
            return

        if cmd == "看灯":
            db, _uid = await self._me(ev)
            n = await extras.lamp_count(db, ev.group_openid or "")
            await self._say(ev, respond,
                            f"🏮 灯塔\n{BAR}\n今天这片海有人点了 {n} 盏灯。\n\n🌙 {pick_text('mood')}")
            return

        if cmd == "合写":
            if not rest:
                await self._say(ev, respond, "把你想添的那句跟在 /合写 后面。", back=False)
                return
            db, uid = await self._me(ev)
            n = await extras.cowrite_add(db, ev.group_openid or "c2c", uid, rest)
            if n == 0:
                await self._say(ev, respond, "🤝 三个人凑成了一段，已经变成风声漂出去了。")
            else:
                await self._say(ev, respond, f"🤝 记下了，还差 {3 - n} 个人。")
            return

        if cmd == "提议":
            if not rest:
                await self._say(ev, respond, "把想立的一条规矩跟在 /提议 后面（4~50 字）。", back=False)
                return
            db, uid = await self._me(ev)
            try:
                rid = await extras.propose_rule(db, uid, rest)
            except SilentFail:
                await self._say(ev, respond, "字数不合适（4~50 字）。", back=False)
                return
            await self._say(ev, respond, f"📜 提议已收下（编号 {rid}）。有 3 个人发 /我守 {rid} 就生效。")
            return

        if cmd == "我守":
            db, uid = await self._me(ev)
            if not rest.strip().isdigit():
                rules = await extras.rules(db)
                lines = ["📜 海规共创", BAR]
                lines += [f"[{rid}] {content}（{kept} 人守{'，已生效' if active else ''}）"
                          for rid, content, kept, active in rules] or ["还没有人提议。"]
                lines += ["", "发 /我守 编号 表示你守这条。", f"🌙 {pick_text('mood')}"]
                await self._say(ev, respond, "\n".join(lines))
                return
            n = await extras.keep_rule(db, uid, int(rest.strip()))
            await self._say(ev, respond, f"📜 记下了，已有 {n} 人守。"
                            + ("这条规矩生效了。" if n >= 3 else ""))
            return

        # ---- 身份设置 ----
        if cmd in ("匿名", "低潮"):
            db, uid = await self._me(ev)
            target_status = "anonymous" if cmd == "匿名" else "lowtide"
            cur = await db.execute("SELECT status FROM account WHERE uid=?", (uid,))
            row = await cur.fetchone()
            now_status = row[0] if row else "active"
            new_status = "active" if now_status == target_status else target_status
            await db.execute("UPDATE account SET status=? WHERE uid=?", (new_status, uid))
            await db.commit()
            tips = {
                "anonymous": "从现在起敏感动作都会匿名出现。",
                "lowtide": "进入低潮：你的动静会变少，随时发一次 /低潮 回来。",
                "active": "回到海面了。",
            }
            await self._say(ev, respond, tips.get(new_status, "已切换。"))
            return

        if cmd == "改名":
            name = rest.strip()
            if not name or len(name) > 12:
                await self._say(ev, respond, "名字 1~12 个字。用法：/改名 清舟")
                return
            db, uid = await self._me(ev)
            await db.execute("UPDATE account SET name=? WHERE uid=?", (name, uid))
            await db.commit()
            await self._say(ev, respond, f"以后你就叫「{name}」了。")
            return

        if cmd == "简介":
            bio = rest.strip()
            if not bio or len(bio) > 30:
                await self._say(ev, respond, "简介 1~30 个字。用法：/简介 会在深夜回话的人")
                return
            db, uid = await self._me(ev)
            await db.execute("UPDATE account SET bio=? WHERE uid=?", (bio, uid))
            await db.commit()
            await self._say(ev, respond, "写好了。下次打开 /我的 就能看见。")
            return

        if cmd == "我的数据":
            db, uid = await self._me(ev)
            acc = await find_account(db, uid)
            if not acc:
                raise SilentFail()
            await self._say(
                ev, respond,
                f"📦 你的数据\n🪪 名片 · {uid}\n✏ 昵称 · {acc.name}\n📝 简介 · {acc.bio or '（空）'}\n"
                f"称号：{acc.title or '（还没有）'}\n状态：{acc.status}\n"
                "所有数据只在这台服务器上，发 /注销 确认 可全部清除。")
            return

        if cmd == "注销":
            if rest.strip() not in ("确认", "确认注销"):
                await self._say(ev, respond, "注销会清空你的名片、瓶子、回音、牵绊、余温和墙上的话，且不可恢复。\n确认的话发：/注销 确认")
                return
            db, uid = await self._me(ev)
            await self._wipe(db, uid)
            await self._say(ev, respond, "已经清空了。你随时可以再用一张新的名片回来。")
            return

    async def _panel_main(self, db, uid, ev) -> tuple:
        snap = await account_snapshot(db, uid)
        head = ""
        if snap:
            card = await asyncio.to_thread(cards.markdown, {
                "name": snap["name"], "uid": snap["uid"],
                "bio": snap["bio"] or "还没有留下话",
                "rep": snap["rep"], "bond": snap["nbond"], "warm": snap["nwarm"],
                "res": snap["nres"], "status": snap["status_tip"],
                "mood": _strip_emoji(snap["mood"]),
            })
            if card:
                head = card
        text = await (render_main_compact(db, uid) if head else render_main(db, uid))
        text = head + text
        n = await meet.same_time_count(db, ev.group_openid or "c2c")
        if ev.kind == "group" and n >= 3:
            text += f"\n\n🎐 同频 · 今天有 {n} 个人在同一段时间里出现。"
        return text, [
            [("🌊 打开菜单", "sea:menu", 1), ("⚙ 设置", "sea:nav:set", 1)],
        ]

    async def _panel_menu(self, db, uid) -> tuple:
        # 菜单页：菜单名 + 一张图 + 一句随机文案，六行分类介绍不写了（按钮上都有）
        if images.enabled():
            text = (f"🌊 海边 · 菜单\n" + images.banner("menu")
                    + f"\n🌙 {pick_text('mood')}")
            if random.random() < 0.1:              # 海的低语：偶尔多一句
                text += f"\n🌊 {random.choice(CFG.WHISPERS)}"
        else:
            text = await render_menu()
        return text, [
            [("🍾漂流瓶", "sea:nav:bottle", 1), ("🪢关系", "sea:nav:rel", 1)],
            [("🎐记忆", "sea:nav:memory", 1), ("🌊群体", "sea:nav:group", 1)],
            [("🪪我", "sea:nav:me", 1), ("⚙设置", "sea:nav:set", 1)],
            [("🕰时空", "sea:nav:time", 1), ("✨仪式", "sea:nav:rite", 1),
             ("🤝共写", "sea:nav:co", 1), ("🪞自我", "sea:nav:self", 1)],
            [("🪪 我的名片", "sea:me", 1)],
        ]

    @staticmethod
    def _rules_text() -> str:
        return ("📖 海规\n一、不追问现实身份，名片就是名片。\n"
                "二、被拒绝不掉心意，也不掉风评。\n"
                "三、瓶子一次往返，不连着聊。\n"
                "四、墙上不留署名，也不打探是谁。\n"
                "五、觉得自己需要沉一沉，就用 /低潮。")

    def _register_panel(self) -> tuple:
        return (
            images.banner("register") +
            "🌊 欢迎来到海边\n"
            f"{BAR}\n"
            "这里只认名片，不认 QQ 号。\n"
            "先注册一张名片，之后所有功能都挂在它下面。\n"
            f"{BAR}\n"
            "注册后这张名片号就固定了，不会变。", [
                [("📝 注册名片", "sea:reg", 1), ("📖 海边规则", "sea:rules", 1)],
            ])

    async def _registered_uid(self, ev):
        db = await self.db()
        return db, await find_uid(db, OpenId(ev.user_openid or ""), self._source(ev))

    async def _panel_cat(self, key: str, db, uid, ev) -> tuple:
        """二级菜单：一级分类下的具体功能，顶图按分类换。"""
        text, rows = await self._panel_cat_body(key, db, uid, ev)
        head = images.banner(key)
        return (head + text if head and text else text), rows

    async def _panel_cat_body(self, key: str, db, uid, ev) -> tuple:
        if key == "bottle":
            return (f"🍾 漂流瓶\n{BAR}\n近海是本群，远海是全部人；深海要主动潜。\n\n🌙 {pick_text('mood')}", [
                [("🍾近海", "sea:input:castnear"), ("🌊远海", "sea:input:castfar", 1)],
                [("🎁盲盒", "sea:input:castblind", 1), ("🎣捞瓶", "sea:pick", 1)],
                [("🌊潜深海", "sea:pickdeep", 1), ("📮看回音", "sea:echo", 1)],
                [("🍾瓶迹", "sea:mybottle", 1), ("⏳胶囊", "sea:capsule", 1)],
            ])
        if key == "rel":
            return (f"🪢 关系\n{BAR}\n心意、往来、牵绊，都收在这里。\n\n🌙 {pick_text('mood')}", [
                [("🤝往来", "sea:social", 1), ("💗心意", "sea:xinyi", 1)],
                [("🪢牵绊", "sea:bond", 1), ("✉️发起绑定", "sea:bindpanel", 1)],
                [("📜相识记录", "/相识记录", 2), ("🔥余温", "sea:warmth", 1)],
            ])
        if key == "memory":
            return (f"🎐 记忆\n{BAR}\n旧事、回响、胶囊，都只给你自己看。\n\n🌙 {pick_text('mood')}", [
                [("🎐回响", "/回响", 2), ("🗂旧事", "/旧事", 2)],
                [("⏳胶囊", "sea:capsule", 1), ("🎭倒影", "/倒影", 2)],
            ])
        if key == "group":
            return (f"🌊 群体\n{BAR}\n这片海上发生的事。\n\n🌙 {pick_text('mood')}", [
                [("🌬风声", "sea:rumor", 1), ("🌤海况", "sea:tide", 1)],
                [("🗺海图", "sea:map", 1), ("🏆榜单", "sea:rank", 1)],
                [("🧱墙", "sea:wall", 1), ("📖海规", "/海规", 2)],
            ])
        if key == "me":
            return (f"🪪 我\n{BAR}\n你在这片海里的样子。\n\n🌙 {pick_text('mood')}", [
                [("🪪名片", "sea:me", 1), ("✏改名", "sea:input:rename")],
                [("📝简介", "sea:input:bio"), ("📦我的海", "sea:mysea", 1)],
            ])
        if key == "time":
            return (f"🕰 时空\n{BAR}\n同一片海，不同时间有不同的样子。\n\n"
                    f"🌤 {engine.state_line()}\n🌙 {pick_text('mood')}", [
                [("🌤海况", "sea:tide", 1), ("🌊潜深海", "sea:pickdeep", 1)],
                [("🍾投远海", "sea:input:castfar", 1), ("📈我的潮汐", "sea:mytide", 1)],
                [("🏮看灯", "sea:lampcount", 1)],
            ])
        if key == "rite":
            return (f"✨ 仪式\n{BAR}\n有些话要有个开始或结束的样子。\n\n🌙 {pick_text('mood')}", [
                [("⏳时间胶囊", "sea:capsule", 1), ("⚰️海葬旧句", "sea:burylist", 1)],
                [("🎂生日", "sea:input:birthday"), ("✍告别语", "sea:howfarewell", 1)],
            ])
        if key == "co":
            return (f"🤝 共写\n{BAR}\n一个人的话是瓶，几个人的话是海。\n\n🌙 {pick_text('mood')}", [
                [("🏮点灯", "sea:lamp", 1), ("🏮看灯", "sea:lampcount", 1)],
                [("✍合写一句", "sea:input:cowrite"), ("🌀接力瓶", "sea:howrelay", 1)],
                [("📜海规共创", "sea:rules2", 1)],
            ])
        if key == "self":
            return (f"🪞 自我\n{BAR}\n只给你自己看的那一部分。\n\n🌙 {pick_text('mood')}", [
                [("🌤心情", "sea:mood:晴", 1), ("🌫心情雾", "sea:mood:雾", 1),
                 ("🌧心情雨", "sea:mood:雨", 1)],
                [("🍾只投", "sea:only:cast", 1), ("🌊只捞", "sea:only:scoop", 1),
                 ("✳都行", "sea:only:", 1)],
                [("📈我的潮汐", "sea:mytide", 1), ("🎐回响", "/回响", 2)],
            ])
        if key == "set":
            acc = await find_account(db, uid)
            status = acc.status if acc else "active"
            return (f"⚙ 设置\n{BAR}\n当前状态 · {status}\n\n🎐 {pick_text('state')}", [
                [("🌗匿名", "sea:toggle:anonymous", 1), ("🌑低潮", "sea:toggle:lowtide", 1)],
                [("📦我的数据", "sea:data", 1), ("🗑注销", "sea:wipe", 1)],
                [("📖 帮助", "sea:help", 1), ("📜 海规", "sea:rules", 1)],
            ])
        return "🌫 这里没有这一页。", None

    async def _panel_warmth(self, db, uid) -> tuple:
        rows = await warmth.list_warmth(db, uid)
        head = images.banner("warmth")
        if not rows:
            return head + f"🔥 {pick_for('empty', ('余温', '旧事'))}", None
        lines = ["🔥 余温", BAR]
        buttons: list[list[tuple]] = []
        for detail, _at in rows:
            lines.append(f"· {detail}")
            m = re.search(r"#([A-Za-z0-9]{5})", detail)
            if m:
                other = "#" + m.group(1)
                buttons.append([(f"🔥重燃 {other[-4:]}", f"sea:rewarm:{other}", 1)])
        lines += ["", f"🌙 {pick_text('mood')}"]
        return head + "\n".join(lines), buttons

    async def _panel_bind(self, db, uid, ev) -> tuple:
        people = await meet.recent(db, ev.group_openid or "c2c", uid, 4)
        if not people:
            return f"✉️ 发起绑定\n{pick_for('empty', ('认识', '人'))}", None
        rows = []
        for pid in people:
            rows.append([
                (f"🪪{pid[-4:]}", f"sea:who:{pid}", 1),
                ("知己", f"sea:bindto:知己:{pid}", 1),
                ("搭档", f"sea:bindto:搭档:{pid}", 1),
                ("宿敌", f"sea:bindto:宿敌:{pid}", 1),
                ("引路人", f"sea:bindto:引路人:{pid}", 1),
            ])
        return (images.banner("bond") + f"✉️ 发起绑定\n选择一个人和一种关系。\n{BAR}\n"
                f"对方同意后才会成立。\n\n🌙 {pick_text('mood')}", rows)

    async def _panel_bottle_trace(self, db, uid) -> tuple:
        st = await stats.my_stats(db, uid)
        return (f"🍾 瓶迹\n{BAR}\n投出去的瓶 · {st['cast']} 个\n"
                f"🎣 被人捞起 · {st['picked']} 次\n"
                f"✍ 收到回应 · {st['replied']} 个\n"
                f"📮 收回的回音 · {st['echoes']} 封\n\n🌙 {pick_text('mood')}", [
            [("🎣去捞瓶", "sea:pick", 1), ("📮看回音", "sea:echo", 1)],
        ])

    async def _panel_social(self, db, uid, ev) -> tuple:
        people = await meet.recent(db, ev.group_openid or "c2c", uid, 4)
        if not people:
            return f"🤝 往来\n{ pick_text('empty') }", None
        rows = []
        for pid in people:
            rows.append([
                (f"🪪{pid[-4:]}", f"sea:who:{pid}", 1),
                ("问候", f"sea:act:问候:{pid}", 1),
                ("赠礼", f"sea:act:赠礼:{pid}", 1),
                ("邀约", f"sea:act:邀约:{pid}", 1),
                ("致意", f"sea:act:致意:{pid}", 1),
            ])
        return (images.banner("rel") + f"🤝 往来\n和谁，送什么？\n{BAR}\n每人对同一人每天 3 次，被拒绝不掉任何东西。\n\n🌙 {pick_text('mood')}", rows)

    async def _panel_capsule(self, db, uid) -> tuple:
        n = await capsule.waiting(db, uid)
        return (images.banner("capsule") + f"⏳ 时间胶囊\n没到期的 {n} 个。\n{BAR}\n"
                f"选天数，再把想说的话跟在指令后面。\n\n🌙 {pick_text('mood')}", [
            [("⏳3天", "sea:input:capsule:3", 1), ("⏳7天", "sea:input:capsule:7", 1),
             ("⏳30天", "sea:input:capsule:30", 1)],
            [("📦我的胶囊", "sea:capsules", 1)],
        ])

    async def _panel_wall(self, db) -> tuple:
        return (images.banner("wall") + f"🧱 墙\n说一句留在这里的话，不留署名。\n{BAR}\n"
                f"悄悄话、祝愿、失物，都贴在这里。\n\n🌙 {pick_text('mood')}", [
            [("🧱上墙", "sea:input:wall", 1), ("✨祝愿", "sea:input:wish", 1),
             ("🙏感谢", "sea:input:thanks", 1)],
            [("🧦失物", "sea:input:lost", 1), ("👀看墙", "sea:wallread", 1)],
        ])

    async def _panel_settings(self, db, uid) -> tuple:
        acc = await find_account(db, uid)
        status = acc.status if acc else "active"
        name = acc.name if acc else "?"
        bio = acc.bio or "（还没有简介）"
        return (images.banner("set") + f"⚙ 设置\n{name}\n「{bio}」\n当前状态：{status}\n\n🎐 {pick_text('state')}", [
            [("✏改名", "/改名 ", 2), ("📝简介", "/简介 ", 2)],
            [("🌗匿名", "sea:toggle:anonymous", 1), ("🌑低潮", "sea:toggle:lowtide", 1)],
            [("📦数据", "sea:data", 1), ("🗑注销", "sea:wipe", 1)],
        ])

    async def _resolve_bond(self, db, uid, rest: str) -> str | None:
        """支持 #名片号 或 牵绊编号前缀。"""
        token = rest.strip().split()[0] if rest.strip() else ""
        if not token:
            return None
        if token.startswith("#"):
            target = token.upper()
            cur = await db.execute(
                "SELECT bond_id FROM bond WHERE ((uid_a=? AND uid_b=?) OR (uid_a=? AND uid_b=?)) "
                "AND status IN ('active','pending','dissolving')",
                (uid, target, target, uid))
            row = await cur.fetchone()
            return row[0] if row else None
        return await bond.find_by_prefix(db, token)

    async def _wipe(self, db, uid) -> None:
        """注销：级联清空本人全部痕迹（设计文档 §2.4）。"""
        emails = [
            ("DELETE FROM daily WHERE uid=?", (uid,)),
            ("DELETE FROM pending_pick WHERE uid=?", (uid,)),
            ("DELETE FROM relation WHERE from_uid=? OR to_uid=?", (uid, uid)),
            ("DELETE FROM bond WHERE uid_a=? OR uid_b=?", (uid, uid)),
            ("DELETE FROM bottle WHERE author=?", (uid,)),
            ("DELETE FROM echo WHERE to_uid=?", (uid,)),
            ("DELETE FROM older WHERE uid=?", (uid,)),
            ("DELETE FROM capsule WHERE uid=?", (uid,)),
            ("DELETE FROM wall WHERE uid=?", (uid,)),
            ("DELETE FROM identity WHERE uid=?", (uid,)),
            ("DELETE FROM account WHERE uid=?", (uid,)),
        ]
        for sql, args in emails:
            await db.execute(sql, args)
        await db.commit()

    # ---------------- 按钮 ----------------
    async def _on_button(self, ev, data: str, respond) -> None:
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""

        if act not in ("reg", "rules"):
            _db, uid = await self._registered_uid(ev)
            if uid is None:
                await self._say(ev, respond, *self._register_panel(), back=False)
                return

        if act == "reg":
            db = await self.db()
            await pending_in.set_pending(db, self._pending_key(ev), "reg_name")
            self._arm_pending()
            await self._say(ev, respond, "✏ 你在海边想叫什么？1~12 个字，直接发给我。", back=False)
            return

        if act == "rules":
            await self._say(ev, respond, self._rules_text(), back=False)
            return

        if act == "hint":
            what = parts[2] if len(parts) > 2 else "cast"
            tip = ("把想说的话跟在 /投瓶 后面，比如：/投瓶 今晚的海很安静"
                   if what == "cast" else "把回的话跟在 /回 后面，比如：/回 有，我也睡不着")
            await self._say(ev, respond, tip)
            return

        if act == "pick":
            db, uid = await self._me(ev)
            got = await bottle.pick(db, uid, ev.group_openid or "")
            if not got:
                await self._say(ev, respond, "海里现在很安静。")
                return
            await self._say(ev, respond, f"你捞到一句话：\n\n「{got['content']}」",
                            [[("回一句", "/回 ", 2), ("放回海里", "sea:putback")]],
                            img="pick")
            return

        if act == "putback":
            db, uid = await self._me(ev)
            bid = await bottle.current_pick(db, uid)
            if not bid:
                raise SilentFail()
            await bottle.put_back(db, uid, bid)
            await self._say(ev, respond, "你把它放回了海里。")
            return

        if act == "input":
            what = parts[2] if len(parts) > 2 else "cast"
            extra = parts[3] if len(parts) > 3 else ""
            prompts = {
                "cast": "🍾 想说什么？50 字以内，直接发给我。",
                "reply": "✍ 回一句给对方，50 字以内。",
                "rename": "✏ 新名字（1~12 字）。",
                "bio": "📝 简介（1~30 字）。",
                "capsule": f"⏳ 写给 {extra or 7} 天后的自己，50 字以内。",
                "wall": "🧱 写一句贴到墙上，50 字以内。",
                "wish": "✨ 许个愿，50 字以内。",
                "thanks": "🙏 想感谢谁？50 字以内。",
                "lost": "🧦 丢了或捡到了什么？50 字以内。",
                "bind": "✉ 输入对方的名片号，比如 #A8F3K。",
                "castnear": "🍾 想投去近海的话，50 字以内。",
                "castfar": "🌊 想投去远海的话，50 字以内（等下一场潮才漂出去）。",
                "castblind": "🎁 盲盒瓶：写下这句话，去哪片海由海决定。",
                "relay": "🌀 想给这个瓶续上哪一句？50 字以内。",
                "birthday": "🎂 生日月-日，比如 03-14。",
                "cowrite": "✍ 想给这片海添哪一句？50 字以内。",
            }
            if what not in prompts:
                raise SilentFail()
            db = await self.db()
            await pending_in.set_pending(db, self._pending_key(ev), what, extra)
            self._arm_pending()
            await self._say(ev, respond, prompts[what], back=False)
            return

        if act in ("pickdeep", "mytide", "lampcount", "burylist", "rules2"):
            cmd = {"pickdeep": "潜", "mytide": "我的潮汐", "lampcount": "看灯",
                   "burylist": "海葬", "rules2": "我守"}[act]
            await self._on_command(ev, cmd, "", respond)
            return

        if act in ("howfarewell", "howrelay"):
            tip = ("✍ 告别语：解除牵绊时可以直接接着发一句，会放进对方的口袋。"
                   if act == "howfarewell" else
                   "🌀 接力瓶：捞到一瓶后点「接力」，续上一句，瓶子会继续漂。")
            await self._say(ev, respond, tip, back=False)
            return

        if act == "mood":
            mood = parts[2] if len(parts) > 2 else "晴"
            db, uid = await self._me(ev)
            try:
                await extras.set_mood(db, uid, mood)
            except SilentFail:
                raise SilentFail()
            await self._say(ev, respond, f"🌤 今天是「{mood}」的天，只影响配图，不留档。")
            return

        if act == "only":
            mode = parts[2] if len(parts) > 2 else ""
            db, uid = await self._me(ev)
            try:
                await extras.set_only(db, uid, mode)
            except SilentFail:
                raise SilentFail()
            tip = {"cast": "只投不捞。", "scoop": "只捞不投。", "": "都放开了。"}[mode]
            await self._say(ev, respond, f"🌗 好，{tip}")
            return

        if act == "lamp":
            target = parts[2] if len(parts) > 2 else ""
            if not target:
                await self._on_command(ev, "点灯", "", respond)
                return
            db, uid = await self._me(ev)
            try:
                await extras.give_lamp(db, ev.group_openid or "", uid, Uid(target))
            except SilentFail:
                await self._say(ev, respond, "这盏灯点不了。", back=False)
                return
            await self._say(ev, respond, "🏮 灯点上了。对方只会在回来时知道「今晚有盏灯为你亮着」。")
            return

        if act == "bury":
            prefix = parts[2] if len(parts) > 2 else ""
            db, uid = await self._me(ev)
            cur = await db.execute(
                "SELECT id FROM bottle WHERE author=? AND id LIKE ?", (uid, prefix + "%"))
            row = await cur.fetchone()
            if not row:
                raise SilentFail()
            await bottle.bury(db, uid, row[0])
            await self._say(ev, respond, "⚰️ 沉下去了。那句话之后谁也捞不到。")
            return

        if act == "xinyi":
            await self._on_command(ev, "心意", "", respond)
            return

        if act == "help":
            await self._say(ev, respond, HELP)
            return

        if act == "menu":
            db, uid = await self._me(ev)
            text, rows = await self._panel_menu(db, uid)
            await self._say(ev, respond, text, rows, back=False)
            return

        if act == "nav":
            key = parts[2] if len(parts) > 2 else "bottle"
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_cat(key, db, uid, ev))
            return

        if act == "social":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_social(db, uid, ev))
            return

        if act == "capsule":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_capsule(db, uid))
            return

        if act == "wall":
            db, _uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_wall(db))
            return

        if act == "settings":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_settings(db, uid))
            return

        if act == "wallread":
            await self._on_command(ev, "墙", "", respond)
            return

        if act == "capsules":
            db, uid = await self._me(ev)
            n = await capsule.waiting(db, uid)
            await self._say(ev, respond, f"你还有 {n} 个胶囊在海里，到时间会自己出现。")
            return

        if act == "data":
            await self._on_command(ev, "我的数据", "", respond)
            return

        if act == "wipe":
            if len(parts) > 2 and parts[2] == "yes":
                db, uid = await self._me(ev)
                await self._wipe(db, uid)
                await self._say(ev, respond, "🗑 已经清空了。你随时可以用一张新的名片回来。", back=False)
                return
            await self._say(
                ev, respond,
                images.banner("farewell") +
                "🗑 注销会清空名片、瓶子、回音、牵绊、余温和墙上的话，且不可恢复。",
                [[("🗑 确认注销", "sea:wipe:yes", 1), ("⬅ 我再想想", "sea:me", 1)]],
                back=False)
            return

        if act == "toggle":
            kind = parts[2] if len(parts) > 2 else "anonymous"
            db, uid = await self._me(ev)
            cur = await db.execute("SELECT status FROM account WHERE uid=?", (uid,))
            row = await cur.fetchone()
            cur_status = row[0] if row else "active"
            new_status = "active" if cur_status == kind else kind
            await db.execute("UPDATE account SET status=? WHERE uid=?", (new_status, uid))
            await db.commit()
            await self._say(ev, respond, {"anonymous": "从现在起敏感动作会匿名出现。",
                                      "lowtide": "进入低潮：随时再点一次回来。",
                                      "active": "回到海面了。"}.get(new_status, "已切换。"))
            return

        if act == "who":
            target = parts[2] if len(parts) > 2 else ""
            await self._on_command(ev, "心意", target, respond)
            return

        if act == "act":
            kind = parts[2] if len(parts) > 2 else "问候"
            target = parts[3] if len(parts) > 3 else ""
            db, uid = await self._me(ev)
            if not target or not await find_account(db, target):
                raise SilentFail()
            val = await relation.act(db, uid, Uid(target), kind)
            await self._say(ev, respond, f"你向 {target} {kind}了。\n对方对你的心意：{val}/100")
            return

        if act == "tide":
            await self._on_command(ev, "海况", "", respond)
            return

        if act == "map":
            await self._on_command(ev, "海图", "", respond)
            return

        if act == "rumor":
            await self._on_command(ev, "风声", "", respond)
            return

        if act == "warmth":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_warmth(db, uid))
            return

        if act == "bindpanel":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_bind(db, uid, ev))
            return

        if act == "mybottle":
            db, uid = await self._me(ev)
            await self._say(ev, respond, *await self._panel_bottle_trace(db, uid))
            return

        if act == "bindto":
            kind = parts[2] if len(parts) > 2 else "知己"
            target = parts[3] if len(parts) > 3 else ""
            db, uid = await self._me(ev)
            if not target or not await find_account(db, target):
                raise SilentFail()
            await bond.request_bond(db, uid, Uid(target), kind)
            await self._say(ev, respond, f"✉️ 已经向 {target} 递出「{kind}」的申请。对方下次打开海边时能看见。")
            return

        if act == "rewarm":
            target = parts[2] if len(parts) > 2 else ""
            db, uid = await self._me(ev)
            if not target or not await find_account(db, target):
                raise SilentFail()
            bid = await bond.reopen(db, uid, Uid(target))
            if bid is None:
                bid = await bond.request_bond(db, uid, Uid(target), "知己")
                await db.execute("UPDATE bond SET affinity=30 WHERE bond_id=?", (bid,))
                await db.commit()
            await self._say(ev, respond, f"🔥 余温重新燃起，已向 {target} 递出牵绊申请。\n建立后这段关系从 80 起。")
            return

        if act in ("echo", "bond", "rank", "mysea"):
            target = {"echo": "看回音", "bond": "牵绊",
                      "rank": "榜单", "mysea": "我的海"}[act]
            await self._on_command(ev, target, "", respond)
            return

        if act == "me":
            await self._on_command(ev, "我的", "", respond)
            return

        if act == "know":
            prefix = parts[2] if len(parts) > 2 else ""
            db, uid = await self._me(ev)
            row = await echo_.find(db, prefix)
            if not row or row[3] != uid:
                raise SilentFail()
            _, _bid, author, _content, _read = row
            await bond.request_bond(db, uid, Uid(author), "知己")
            await self._say(ev, respond, "已经向海那边的人递出相识的请求。对方回到海边时才会看见。")
            return

        if act.startswith("b") and act in ("bok", "bno", "bdis", "bundo"):
            prefix = parts[2] if len(parts) > 2 else ""
            db, uid = await self._me(ev)
            bid = await bond.find_by_prefix(db, prefix)
            if not bid:
                raise SilentFail()
            if act == "bok":
                await bond.accept_bond(db, bid, uid)
                await self._say(ev, respond, "牵绊已成立。")
            elif act == "bno":
                await bond.reject_bond(db, bid, uid)
                await self._say(ev, respond, "你拒绝了这条申请。对方不会掉任何东西。")
            elif act == "bdis":
                await bond.dissolve_bond(db, bid, uid)
                await self._say(ev, respond, "解除已发起，7 天后生效。这段时间里你还可以撤销。")
            else:
                await bond.undo_dissolve(db, bid, uid)
                await self._say(ev, respond, "撤销了，牵绊还在。")
            return

    # ---------------- 渲染 ----------------
    BACK = ("⬅ 返回", "sea:me")

    async def _say(
        self, ev, respond, text: str, rows: list[list[tuple]] | None = None, *,
        back: bool = True, img: str = "", img_size: tuple[int, int] = (900, 453),
    ) -> None:
        """先走 Markdown + 按钮；失败降级纯文本，保证一条消息发完。

        back=True 时自动在最后补一行「返回主菜单」，二级页和结果消息都有回头路。
        """
        if img:
            text = images.banner(img, *img_size) + text
        rows = [list(r) for r in (rows or [])]
        if back and len(rows) < 5 and not any(
                item[1] == self.BACK[1] for row in rows for item in row):
            rows.append([self.BACK])
        kb = keyboard(rows) if rows else None

        # 待领事件（胶囊/灯/生日…）并进本次回复，一次最多 2 条
        inbox = _INBOX.get()
        if inbox:
            text = text + "\n\n" + "\n\n".join(inbox)
            _INBOX.set([])

        # 群里回复时先 @ 触发的人（平台要求：@ 标签必须写在 markdown 内容里）
        # 注意：群里的按钮互动事件 kind 是 interaction，只能按 group_openid 判断，
        # 否则点按钮出来的菜单/二级页全部漏 @。
        if ev is not None and ev.group_openid and ev.user_openid:
            text = f'<qqbot-at-user id="{ev.user_openid}" />\n{text}'
        try:
            ok = await respond(markdown={"content": text}, keyboard=kb)
        except TypeError:
            ok = await respond(text=text)
        if ok:
            return
        plain = text
        if rows:
            hints = " ／ ".join(item[0] for row in rows for item in row)
            plain = f"{text}\n\n（按钮不可用，改用指令：{hints}）"
        await respond(text=plain)
