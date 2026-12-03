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

        # ②.5 海边模块优先接管：/我的 /投瓶 … 与 sea: 按钮
        if await self.seaside.handle(ev, self._seaside_responder(ev)):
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
