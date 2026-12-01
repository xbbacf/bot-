"""
组装入口：python main.py ws | python main.py webhook

★ 二次开发只改本文件的 App.handler（以及新增自己的 handler 文件）。
  qqcore/ 六个模块是「协议运行时」，除非官档改版，否则不要动。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from qqcore import (
    EventBus,
    Inbound,
    Sender,
    Settings,
    Signer,
    Store,
    TokenManager,
    make_router,
)
import qqgroup_admin as ga
from groupmode import ModeGate, ModeStore
from qqcore.control import ControlPlane
from qqcore.gateway import Gateway
from seaside import Seaside
from web.api import make_admin_router
from web.auth import AdminAuth

_WEB_DIR = Path(__file__).resolve().parent / "web"
# 前端是构建产物：优先用 Soybean Admin 的 web/spa，没有就用旧的静态页兜底
SPA_DIR = _WEB_DIR / "spa"
STATIC_DIR = SPA_DIR if (SPA_DIR / "index.html").is_file() else _WEB_DIR / "static"

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s | %(message)s")
log = logging.getLogger("demo")

BTN_RE = re.compile(r"^act:([\w:.\-]+):v(\d+)$")
CMD_RE = re.compile(r"^/act\s+([\w:.\-]+)\s*$")
# 群消息里的 @机器人 前缀（<@!123456>）要先剥掉，否则 "/我的" 判断不出来
MENTION_RE = re.compile(r"<@!?[^>]+>")
# 群管指令（走 qqgroup_admin 的指令管道；/menu 留给老菜单，避免抢）
GA_COMMANDS = {
    "help", "info", "join", "approve", "mute", "unmute", "muteall",
    "recall", "kick", "members", "blacklist", "strategies", "panel",
    "everyone", "media", "card", "buttons",
}
# 切换模式的口令
MODE_CMDS = {"/模式", "/mode", "/功能"}
ADMIN_MENU_CMDS = {"/管理", "/群管菜单", "/admin"}


def _clean_text(raw: str) -> str:
    return MENTION_RE.sub("", raw or "").replace("／", "/").strip()

SCREENS = {
    "root": ("## 主菜单\n请选择一项：", (
        ("我的订单", "order:list", 1), ("改昵称", "profile:nick", 0),
        ("帮助", "help:show", 0), ("返回", "nav:root", 0),
    )),
    "order": ("## 我的订单\n- 11-28 已签收\n- 11-20 运输中", (
        ("返回主菜单", "nav:root", 1),
    )),
    "help": ("## 帮助\n发 `/menu` 拉起菜单；旧消息上的按钮会失效。", (
        ("返回主菜单", "nav:root", 1),
    )),
}
ROUTES = {
    ("root", "order:list"): "order",
    ("root", "help:show"): "help",
    ("*", "menu"): "root",
    ("*", "nav:root"): "root",
}


ADMIN_MENU_TEXT = """**🛡 群管菜单**

点按钮直接执行；管理类指令需要群主 / 管理员，机器人也要是群管理员。
按不了的项会回一句说明，不会假装成功。"""


def _admin_menu_keyboard() -> dict:
    kb = ga.Keyboard()
    kb.row(
        ga.Button("📋 群信息", "/info", button_id="am_info", action_type=1),
        ga.Button("📥 入群申请", "/join", button_id="am_join", action_type=1),
        ga.Button("👥 成员", "/members", button_id="am_members", action_type=1),
    )
    kb.row(
        ga.Button("🔇 禁言状态", "/muteall", button_id="am_muteall", action_type=1),
        ga.Button("📱 指令面板", "/panel", button_id="am_panel", action_type=1),
        ga.Button("📖 帮助", "/help", button_id="am_help", action_type=1),
    )
    return kb.build()


class App:
    def __init__(self) -> None:
        self.s = Settings.from_env()
        self.tokens = TokenManager(self.s)
        self.bus = EventBus()
        self.signer = Signer(self.s.app_secret, self.s.signature_tolerance)
        self.auth = AdminAuth(self.s)

        # 服务器多 worker / 多容器：配了 QQ_REDIS_URL 就自动换成 Redis 版
        if self.s.redis_url:
            from qqcore.redis_store import RedisGuard, RedisStore
            self.store = RedisStore(self.s.redis_url, self.s.session_ttl)
            self.sender = Sender(self.s, self.tokens, guard=RedisGuard(
                self.s.redis_url, self.s.bot_qpm,
                self.s.target_qpm, self.s.max_reply_per_event))
            log.info("状态层=Redis（多 worker 安全）")
        else:
            self.store = Store(self.s.session_ttl)
            self.sender = Sender(self.s, self.tokens)
            log.info("状态层=内存（仅限单 worker）")

        # 控制面数据（事件/投递/审计/指标），与状态层共用同一 Redis
        self.control = ControlPlane(self.s)
        self.control.bind_sessions(self.store)

        # 海边：《海边》匿名社交模块（懒加载 SQLite，不配就完全不影响启动）
        self.seaside = Seaside(
            os.getenv("SEASIDE_DB", str(Path(__file__).resolve().parent / "data" / "seaside.db"))
        )

        # 群管：官方 v2 的群管理能力（禁言/审批/成员/撤回/@全体/图文卡片）
        # 复用同一个 TokenManager 与 httpx 客户端，不额外取 token、不引入 aiohttp
        extra_admins = {
            x.strip() for x in (os.getenv("GROUP_ADMIN_EXTRA") or "").split(",") if x.strip()
        }
        transport = ga.ProjectTransport(self.tokens, base_url=self.s.api_base)
        self.group_api = ga.GroupAdminAPI(
            app_id=self.s.app_id, client_secret=self.s.app_secret,
            transport=transport, token_provider=self.tokens.get,
            base_url=self.s.api_base,
        )
        self.group_cmd = ga.GroupCommandHandler(self.group_api, extra_admins=extra_admins)
        self.mode_gate = ModeGate(
            self.group_api,
            ModeStore(os.getenv("SEASIDE_DB",
                                str(Path(__file__).resolve().parent / "data" / "seaside.db"))),
            extra_admins=extra_admins,
        )
        # 成员变动 / 入群申请：只有订阅了 1<<24 才会收到，默认关闭
        self.welcome = ga.WelcomeService(self.group_api)
        self.joins = ga.JoinApprovalService(self.group_api)

        self.bus.on(self.handler)

    def _seaside_responder(self, ev: Inbound):
        """把 App.send 收成海边模块要的 respond(**kw) -> bool。"""
        async def respond(*, text=None, markdown=None, keyboard=None) -> bool:
            r = await self.send(ev, text=text, markdown=markdown, keyboard=keyboard)
            return r.ok
        return respond

    # ---------------- 业务层：唯一需要你改的地方 ----------------
    async def handler(self, ev: Inbound) -> None:
        """统一入口：记录一次事件处理的耗时（首页的 P50/P95 用）。"""
        started = time.perf_counter()
        try:
            await self._handle_event(ev)
        finally:
            try:
                await self.control.record_latency(
                    (time.perf_counter() - started) * 1000)
            except Exception:                   # noqa: BLE001
                log.exception("延迟统计失败")

    async def _handle_event(self, ev: Inbound) -> None:
        # ① 互动 ACK 优先：3 秒超时，绝不 await 任何模型/DB 之后再 ACK
        await self.sender.ack_interaction(ev)

        # ② 幂等：平台会重复推同一个 msg_id / 重投 Webhook
        key = ev.interaction_id or ev.msg_id or ev.event_id
        if not await self.store.claim(key):
            return

        text0 = _clean_text(ev.content) if ev.content else ""

        # 消息事件里带 member_role：群主/管理员说过话就记成已验证身份，
        # 免得他点菜单按钮时还要查「成员信息」那个内邀接口。
        if ev.kind == "group" and ev.user_role in ("owner", "admin") and ev.group_openid:
            try:
                await self.mode_gate.store.remember_owner(ev.group_openid, ev.user_openid or "")
            except Exception:                     # noqa: BLE001
                log.exception("记录群主身份失败")

        # ②.2 机器人进群：发模式选择卡，由群主决定开哪套功能
        if ev.kind == "notice" and ev.type == "GROUP_ADD_ROBOT" and ev.group_openid:
            operator = ((ev.raw.get("d") or {}).get("op_member_openid") or "")
            await self.mode_gate.on_bot_added(ev.group_openid, operator, ev.event_id)
            return

        # ②.2.1 成员进群欢迎 / 入群申请（需 QQ_INTENT_GROUP_MEMBER=true 且平台已授权）
        if ev.kind == "notice" and ev.type == "GROUP_MEMBER_ADD":
            try:
                await self.welcome.on_member_add(ev.raw)
            except Exception:                     # noqa: BLE001
                log.exception("欢迎语发送失败")
            return
        if ev.kind == "notice" and ev.type == "GROUP_JOIN_REQUEST":
            try:
                await self.joins.on_join_request(ev.raw)
            except Exception:                     # noqa: BLE001
                log.exception("入群申请处理失败")
            return

        # ②.2.8 群管菜单按钮：data 就是指令文本，先解析点击者角色再执行
        if ev.kind == "interaction" and (ev.button_data or "").startswith("/"):
            if not await self.mode_gate.allows(ev.group_openid, "admin"):
                await self._seaside_responder(ev)(
                    text="🛡 本群现在是「海边模式」，群管功能没开。")
                return
            role = await self.mode_gate.resolve_role(ev.group_openid, ev.user_openid or "")
            await self.group_cmd.dispatch_text(
                ev.button_data,
                group_openid=ev.group_openid or "",
                event_id=ev.event_id or "",
                author_openid=ev.user_openid or "",
                author_role=role or "member",
            )
            return

        # ②.3 模式卡按钮：先验身份（群主/管理员）再落库
        if ev.kind == "interaction" and (ev.button_data or "").startswith("gm:"):
            await self.mode_gate.handle_button(ev, self._seaside_responder(ev))
            return

        # ②.4 群主发 /模式：重发卡片
        if ev.kind == "group" and text0 in MODE_CMDS:
            await self.mode_gate.request_card(ev, self._seaside_responder(ev))
            return

        # ②.4.5 群管菜单
        if ev.kind == "group" and text0 in ADMIN_MENU_CMDS:
            if not await self.mode_gate.allows(ev.group_openid, "admin"):
                await self._seaside_responder(ev)(
                    text="🛡 本群现在是「海边模式」，群管功能没开。群主发 /模式 可切换。")
                return
            await self.send(ev, markdown={"content": ADMIN_MENU_TEXT},
                            keyboard=_admin_menu_keyboard())
            return

        # ②.5 群里第一次交互：发一次模式卡，之后不再打扰
        if ev.kind == "group" and text0:
            try:
                await self.mode_gate.maybe_first_card(ev, self._seaside_responder(ev))
            except Exception:                     # noqa: BLE001
                log.exception("首次模式卡发送失败")

        # ②.6 按群模式决定两套功能各自可用
        seaside_on, admin_on = True, True
        if ev.group_openid:
            seaside_on = await self.mode_gate.allows(ev.group_openid, "seaside")
            admin_on = await self.mode_gate.allows(ev.group_openid, "admin")

        if seaside_on:
            if await self.seaside.handle(ev, self._seaside_responder(ev)):
                return
        elif text0.startswith("/") or (ev.button_data or "").startswith("sea:"):
            await self._seaside_responder(ev)(
                text="🌊 本群现在是「群管模式」，海边玩法没开。群主发 /模式 可切换。")
            return

        # ②.7 群管指令（/info /mute /join /everyone …）
        if ev.kind == "group" and text0.startswith("/") and len(text0) > 1:
            cmd_name = text0[1:].split()[0].lower()
            if cmd_name in GA_COMMANDS:
                if not admin_on:
                    await self._seaside_responder(ev)(
                        text="🛡 本群现在是「海边模式」，群管功能没开。群主发 /模式 可切换。")
                    return
                await self.group_cmd.dispatch_text(
                    text0,
                    group_openid=ev.group_openid or "",
                    msg_id=ev.msg_id or "",
                    event_id=ev.event_id or "",
                    author_openid=ev.user_openid or "",
                    author_role=ev.user_role or "member",
                    mentions=ev.mentions,
                )
                return

        # ③ 群聊开了全量消息时，只放行 / 前缀，避免每句话都过状态机
        if ev.kind == "group" and ev.content and not text0.startswith("/"):
            return

        sess = await self.store.get(ev.session_key)

        action, version = None, None
        if ev.kind == "interaction":
            parsed = BTN_RE.match(ev.button_data or "")
            if not parsed:
                return
            action, version = parsed.group(1), int(parsed.group(2))
        else:
            text = _clean_text(ev.content)
            if text in ("/menu", "菜单"):
                action = "menu"
            elif CMD_RE.match(text):
                action = CMD_RE.match(text).group(1)  # 降级菜单的文本指令
            else:
                return

        # ④ 防旧消息按钮重放（纯文本 /act 不校验版本，保证降级可用）
        if version is not None and sess.version and version != sess.version:
            log.info("旧菜单按钮已失效，丢弃 %s v%s", action, version)
            return

        nxt = ROUTES.get((sess.screen, action)) or ROUTES.get(("*", action))
        if not nxt:
            return
        await self.store.transition(ev.session_key, screen=nxt, state="CHOOSING")

        # ⑤ 一屏 = 一条消息；主路径失败自动降级纯文本
        await self.render(ev, nxt, sess.version)

    async def render(self, ev: Inbound, screen_key: str, version: int) -> None:
        title, items = SCREENS[screen_key]
        keyboard = {
            "content": {"rows": [{
                "buttons": [{
                    "id": f"b{i}",
                    "render_data": {"label": label, "visited_label": "已处理", "style": style},
                    "action": {
                        "type": 1,  # 回调按钮 → INTERACTION_CREATE
                        "data": f"act:{act}:v{version}",
                        # 官档必填；不传默认「仅管理者可操作」，普通用户点了报「无权限操作」
                        "permission": {"type": 2},
                        "unsupport_tips": "请升级 QQ 客户端后重试",
                    },
                } for i, (label, act, style) in enumerate(items)],
            }]},
        }
        content = title
        if ev.group_openid and ev.user_openid:
            # 群内回复先 @ 触发的人（@ 标签必须写在 markdown 内容里）
            # 按钮互动事件 kind 是 interaction，按 group_openid 判断才不会漏
            content = f'<qqbot-at-user id="{ev.user_openid}" />\n{title}'
        r = await self.send(ev, markdown={"content": content}, keyboard=keyboard)
        if r.ok:
            return
        log.warning("Markdown/按钮失败(%s)，降级纯文本：%s", r.reason, r.code)
        lines = [title, ""] + [
            f"{i}. {label} → 发送 `/act {act}`" for i, (label, act, _) in enumerate(items, 1)
        ]
        await self.send(ev, text="\n".join(lines))

    # ---------------- 运行时组装 ----------------
    async def send(self, ev: Inbound, **kw):
        """统一发送入口：业务与网站都走这里，自动记投递日志。"""
        r = await self.sender.send(ev, **kw)
        # markdown 既可能是 {"content": ...} 也可能直接是字符串，别在这里炸掉投递日志
        md = kw.get("markdown")
        preview = kw.get("text") or (md.get("content", "") if isinstance(md, dict) else (md or ""))
        await self.control.record_delivery(
            kind=ev.kind, target=ev.target or "", mode=kw.get("mode", "passive"),
            result=r, text_preview=preview,
        )
        return r

    async def on_event(self, payload: dict) -> None:
        # 先落控制面日志（异常隔离，绝不影响回调 ACK 与业务）
        try:
            await self.control.record_event(payload)
        except Exception:  # noqa: BLE001
            log.exception("控制面记录事件失败")
        await self.bus.emit(payload)

    async def run_ws(self) -> None:
        log.info("WS 模式 intents=0x%x", self.s.intents)
        gw = Gateway(self.s, self.tokens, self.on_event)
        try:
            await gw.run()
        finally:
            await self.tokens.aclose()

    async def _seaside_periodic(self) -> None:
        """海边定时任务：牵绊 pending 超时 / 解除冷却到期 → 结束并写余温。

        多 worker 都会起这个任务，但结束动作在 SQL 里带 status 条件抢占，
        只有真正改到行的那次会写余温，重复执行是安全的。
        """
        from seaside.services.bond import expire_pending_and_dissolving

        await asyncio.sleep(60)
        while True:
            try:
                db = await self.seaside.db()
                n = await expire_pending_and_dissolving(db)
                if n:
                    log.info("海边：结算了 %d 段到期关系", n)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("海边定时任务失败")
            await asyncio.sleep(3600)

    def create_app(self) -> FastAPI:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def lifespan(_app: FastAPI):
            task = asyncio.create_task(self._seaside_periodic())
            try:
                yield
            finally:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

        # 服务器公网部署：关掉 /docs /openapi.json，别把内部信息暴露出去
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

        # ① 平台回调：验签、op13 挑战、op12 ACK，与管理端完全隔离
        app.include_router(make_router(
            self.s, self.signer, self.on_event,
            background=self.s.webhook_background,
        ))

        @app.get("/healthz")
        async def healthz():
            # 仅内网/容器健康检查用；反代不要把这条路径放到公网
            return {"ok": True, "redis": bool(self.s.redis_url)}

        # ② 网站控制端：没配 ADMIN_PASSWORD + ADMIN_SECRET 就整体不挂载（安全默认关闭）
        if self.auth.enabled:
            app.include_router(make_admin_router(
                self, self.auth, SCREENS, ROUTES
            ))
            app.mount("/admin", StaticFiles(directory=str(STATIC_DIR), html=True),
                      name="admin")
            log.info("网站控制端已挂载 /admin（写操作=%s）",
                     self.s.admin_allow_write)
        else:
            log.warning("网站控制端未挂载：请配置 ADMIN_PASSWORD + ADMIN_SECRET")

        return app

    def run_webhook(self) -> None:
        import uvicorn
        log.info("Webhook 模式 path=%s background=%s",
                 self.s.webhook_path, self.s.webhook_background)
        uvicorn.run(self.create_app(), host=self.s.host, port=self.s.port)


def create_app() -> FastAPI:
    """给 `uvicorn deploy.asgi:app --workers N` 用的模块级工厂。"""
    return App().create_app()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "ws"
    a = App()
    if mode == "webhook":
        a.run_webhook()
    elif mode == "ws":
        asyncio.run(a.run_ws())
    else:
        raise SystemExit(f"未知模式 {mode}，用 ws 或 webhook")
