"""
网站控制端接口。

路由分两类：
  /qqbot/callback   平台回调（webhook_sign.py，验签，不接受管理员身份）
  /admin/api/*      管理端（本文件，cookie/Bearer 鉴权）
两条链路完全隔离，反代可以只放行这两段路径。

设计原则：
  - 默认只读观测；写操作需 ADMIN_ALLOW_WRITE=true + CSRF 头 + 强制留审计
  - 网站不持有 AppSecret，也不返回任何凭证字段
  - 网站不能伪造被动回复：只暴露 active / wakeup 两种 mode
  - OpenID 在响应里一律掩码，清空会话用不可逆 ref
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from qqcore.control import clip, mask
from qqcore.events import Inbound
from .auth import AdminAuth, make_token

log = logging.getLogger("admin")

OPENID_RE = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")

_FULL_KEYS = ("user_full", "group_full", "target_full")


def _reveal(request) -> bool:
    """列表默认打码；管理端点开完整 ID 时才带 *_full 字段。"""
    return (request.query_params.get("reveal") or "") in ("1", "true", "yes")


def _strip_full(items: list[dict], reveal: bool) -> list[dict]:
    if reveal:
        return items
    return [{k: v for k, v in it.items() if k not in _FULL_KEYS} for it in items]


def _sea_state() -> dict:
    """海边的时空信息（节气/月相/海况/下一潮/雾夜），只读聚合。"""
    try:
        from seaside import engine as sea_engine
        ts = time.time()
        return {
            "line": sea_engine.state_line(ts),
            "state": sea_engine.sea_state(ts),
            "moon": sea_engine.moon_phase(ts),
            "deep_night": sea_engine.is_deep_night(ts),
            "next_tide": int(sea_engine.next_tide(ts)),
        }
    except Exception as e:                      # noqa: BLE001
        log.warning("海况读取失败：%s", e)
        return {}
MAX_TEXT = 2000


def make_admin_router(ctx, auth: AdminAuth, screens: dict, routes: dict) -> APIRouter:
    r = APIRouter(prefix="/admin/api")
    cp = ctx.control

    # ---------------- 鉴权 ----------------
    @r.post("/auth/login")
    async def login(request: Request):
        if not auth.enabled:
            return JSONResponse({"ok": False, "error": "控制端未配置 ADMIN_PASSWORD/ADMIN_SECRET"},
                                status_code=503)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "bad json")
        if not auth.login_ok(str(body.get("password", ""))):
            raise HTTPException(401, "密码错误")
        resp = JSONResponse({"ok": True, "ttl": auth.s.admin_session_ttl})
        resp.set_cookie(value=make_token(auth.s.admin_secret, auth.s.admin_session_ttl),
                        **auth.cookie_kwargs())
        return resp

    @r.post("/auth/logout")
    async def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("qqadmin", path="/admin")
        return resp

    @r.get("/auth/me")
    async def me(request: Request):
        actor = auth.actor(request)
        return {
            "authenticated": bool(actor),
            "actor": actor,
            "enabled": auth.enabled,
            "write_enabled": auth.s.admin_allow_write,
            "redis": cp.redis_mode,
        }

    # ---------------- 只读观测 ----------------
    @r.get("/overview")
    async def overview(request: Request):
        auth.require(request)
        return await cp.overview(
            sandbox=ctx.s.sandbox,
            webhook_path=ctx.s.webhook_path,
            background=ctx.s.webhook_background,
            health={"ok": True, "redis": cp.redis_mode},
        )

    @r.get("/events")
    async def events(request: Request, limit: int = 50, type: str | None = None):
        auth.require(request)
        items = await cp.events(min(max(limit, 1), 200), type)
        return {"items": _strip_full(items, _reveal(request))}

    @r.get("/features")
    async def features(request: Request, limit: int = 200):
        """最近的事件里，哪些功能被用得最多（指令/按钮都算）。"""
        auth.require(request)
        items = await cp.events(min(max(limit, 1), 200), None)
        counts: dict[str, int] = {}
        for it in items:
            text = (it.get("content") or "").strip()
            data = it.get("button_data") or ""
            key = ""
            if text.startswith("/"):
                key = text[1:].split()[0] if text[1:].strip() else ""
            elif data.startswith("sea:"):
                parts = data.split(":")
                if len(parts) > 1:
                    key = {"input": "输入", "nav": "菜单", "act": "动作",
                           "toggle": "开关", "bindto": "发起绑定"}.get(parts[1], parts[1])
            if key:
                counts[key] = counts.get(key, 0) + 1
        top = sorted(counts.items(), key=lambda x: -x[1])[:10]
        return {"items": [{"name": k, "n": v} for k, v in top],
                "scanned": len(items)}

    @r.get("/deliveries")
    async def deliveries(request: Request, limit: int = 50, unknown: bool = False):
        auth.require(request)
        items = await cp.deliveries(min(max(limit, 1), 200), unknown)
        return {"items": _strip_full(items, _reveal(request))}

    @r.get("/audit")
    async def audit(request: Request, limit: int = 50):
        auth.require(request)
        return {"items": await cp.audit(min(max(limit, 1), 200))}

    @r.get("/sessions")
    async def sessions(request: Request, limit: int = 50):
        auth.require(request)
        return {"items": await cp.sessions(min(max(limit, 1), 200))}

    @r.get("/config")
    async def config(request: Request):
        auth.require(request)
        # 白名单：绝不返回 app_secret / admin_* 凭证 / redis_url（可能含密码）
        s = ctx.s
        return {
            "mode": "webhook",
            "sandbox": s.sandbox,
            "api_base": s.api_base,
            "webhook_path": s.webhook_path,
            "verify_webhook": s.verify_webhook,
            "webhook_background": s.webhook_background,
            "signature_tolerance": s.signature_tolerance,
            "intents": hex(s.intents),
            "redis_enabled": bool(s.redis_url),
            "log_size": s.admin_log_size,
            "limits": {
                "bot_qpm": s.bot_qpm,
                "target_qpm": s.target_qpm,
                "max_reply_per_event": s.max_reply_per_event,
                "session_ttl": s.session_ttl,
            },
            "write_enabled": s.admin_allow_write,
            "note": "凭证字段一律不下发；intents 仅对 WebSocket 生效",
        }

    @r.get("/screens")
    async def get_screens(request: Request):
        auth.require(request)
        return {
            "screens": {
                k: {"title": v[0], "items": [
                    {"label": i[0], "action": i[1], "style": i[2]} for i in v[1]
                ]} for k, v in screens.items()
            },
            "routes": [
                {"from": a, "action": b, "to": c}
                for (a, b), c in routes.items()
            ],
            "editable": False,
            "note": "菜单定义当前在 main.py 中，网站只读；热更新需另做配置中心",
        }

    @r.get("/stream")
    async def stream(request: Request):
        auth.require(request)

        async def gen():
            q = await cp.subscribe()
            try:
                yield ": connected\n\n"
                while True:
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                await cp.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        })

    # ---------------- 海边数据（只读聚合，绝不返回内容）----------------
    @r.get("/seaside")
    async def seaside_stats(request: Request):
        auth.require(request)
        try:
            db = await ctx.seaside.db()

            async def count(sql: str, args: tuple = ()) -> int:
                cur = await db.execute(sql, args)
                row = await cur.fetchone()
                return int(row[0] or 0) if row else 0

            bottles = {
                "total": await count("SELECT COUNT(*) FROM bottle"),
                "floating": await count("SELECT COUNT(*) FROM bottle WHERE status='floating'"),
                "waiting": await count("SELECT COUNT(*) FROM bottle WHERE status='waiting'"),
                "sealed": await count("SELECT COUNT(*) FROM bottle WHERE status='sealed'"),
                "buried": await count("SELECT COUNT(*) FROM bottle WHERE status='buried'"),
            }
            bonds = {
                "active": await count("SELECT COUNT(*) FROM bond WHERE status='active'"),
                "pending": await count("SELECT COUNT(*) FROM bond WHERE status='pending'"),
                "dissolving": await count("SELECT COUNT(*) FROM bond WHERE status='dissolving'"),
            }
            now = time.time()
            return {
                "ok": True,
                "accounts": await count("SELECT COUNT(*) FROM account"),
                "active_today": await count(
                    "SELECT COUNT(*) FROM account WHERE last_seen>?", (now - 86400,)),
                "bottles": bottles,
                "bonds": bonds,
                "walls": await count("SELECT COUNT(*) FROM wall"),
                "capsules_pending": await count(
                    "SELECT COUNT(*) FROM capsule WHERE delivered=0"),
                "echoes_unread": await count("SELECT COUNT(*) FROM echo WHERE read=0"),
                "lamps_today": await count("SELECT COUNT(*) FROM lamp WHERE at>?",
                                           (now - 86400,)),
                "inbox_pending": await count(
                    "SELECT COUNT(*) FROM inbox WHERE delivered=0"),
                "state": _sea_state(),
                "note": "只给聚合数字，不下发任何一句话的内容",
            }
        except Exception as e:                      # noqa: BLE001
            log.warning("海边数据读取失败：%s", e)
            return {"ok": False, "reason": "海边数据库未就绪"}

    # ---------------- 写操作（默认关闭）----------------
    @r.post("/messages")
    async def send_message(request: Request):
        actor = auth.require_write(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "bad json")

        kind = body.get("kind")
        target = str(body.get("target", ""))
        text = str(body.get("text", ""))
        mode = body.get("mode", "active")
        reason = str(body.get("reason", "")).strip()
        dry_run = bool(body.get("dry_run", False))

        if kind not in ("c2c", "group"):
            raise HTTPException(400, "kind 必须是 c2c 或 group")
        if not OPENID_RE.match(target):
            raise HTTPException(400, "target 必须是合法 OpenID（不能是 QQ 号/群号）")
        # 网站没有真实 msg_id / event_id，禁止伪造被动回复
        if mode not in ("active", "wakeup"):
            raise HTTPException(400, "mode 只能是 active 或 wakeup（被动回复必须由真实事件触发）")
        if mode == "wakeup" and kind != "c2c":
            raise HTTPException(400, "wakeup 仅单聊可用")
        if not text or len(text) > MAX_TEXT:
            raise HTTPException(400, f"text 长度需在 1–{MAX_TEXT}")
        if not reason:
            raise HTTPException(400, "写操作必须填写 reason，会写入审计日志")

        ev = Inbound(
            event_id=f"admin:{uuid.uuid4().hex}",
            type="ADMIN_SEND", kind=kind,
            user_openid=target if kind == "c2c" else None,
            group_openid=target if kind == "group" else None,
            content=text,
        )

        if dry_run:
            await cp.record_audit(actor=actor, action="message.dry_run",
                                  params={"kind": kind, "target": target,
                                          "mode": mode, "text": text, "reason": reason},
                                  result="dry run，未发送", ok=True)
            return {"ok": True, "dry_run": True, "would_send": {
                "endpoint": f"/v2/{'groups' if kind == 'group' else 'users'}/{mask(target)}/messages",
                "mode": mode, "text_preview": clip(text, 60),
            }}

        result = await ctx.send(ev, text=text, mode=mode)
        await cp.record_audit(
            actor=actor, action="message.send",
            params={"kind": kind, "target": target, "mode": mode,
                    "text": text, "reason": reason},
            result=f"ok={result.ok} code={result.code} {result.reason}",
            ok=result.ok,
        )
        return {
            "ok": result.ok,
            "code": result.code,
            "retryable": result.retryable,
            "delivery_unknown": result.delivery_unknown,
            "reason": result.reason,
            "note": "主动消息需权限且用户可关闭；失败不承诺送达",
        }

    @r.delete("/sessions/{ref}")
    async def clear_session(ref: str, request: Request):
        actor = auth.require_write(request)
        if not re.fullmatch(r"[0-9a-f]{16}", ref):
            raise HTTPException(400, "非法 ref")
        ok = await cp.clear_by_ref(ref)
        await cp.record_audit(actor=actor, action="session.clear",
                              params={"ref": ref}, result="cleared" if ok else "not found",
                              ok=ok)
        return {"ok": ok, "note": "not found 可能是会话已自然过期"}

    return r
