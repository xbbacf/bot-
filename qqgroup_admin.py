"""
QQ 官方机器人 · 群管理功能层 v2（Python 3.11+ / asyncio，单文件、零框架侵入）

只做「功能」：不启动事件循环、不建 WebSocket、不接管路由。框架里挂几行即可：

    from qq_group_admin import GroupAdminAPI, GroupCommandHandler, InteractionHandler

    api     = GroupAdminAPI(app_id=APPID, client_secret=SECRET,
                            session=框架已有的 aiohttp.ClientSession)  # 可选
    cmd     = GroupCommandHandler(api)
    interact = InteractionHandler(api, command_handler=cmd)

    # 事件分发（整包 payload 直接丢进来，内部按 t 区分）
    async def on_event(payload):
        t = payload.get("t", "")
        if t in ("GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"):
            await cmd.dispatch(payload)
        elif t == "INTERACTION_CREATE":
            await interact.dispatch(payload)
        elif t == "GROUP_JOIN_REQUEST":
            await joins.dispatch(payload)
        elif t == "GROUP_MEMBER_ADD":
            await welcome.dispatch(payload)

    # 框架退出时
    await api.aclose()

【框架侧 intents 必须包含】
    GROUP_AND_C2C_EVENT (1<<25)  → @消息 / 全量群消息 / 机器人进退群
    GROUP_MEMBER_EVENT  (1<<24)  → GROUP_JOIN_REQUEST / GROUP_MEMBER_ADD / REMOVE
    INTERACTION         (1<<26)  → 按钮回调 INTERACTION_CREATE
少订一位，对应事件根本收不到；权限未开通就硬订，Identify 可能被拒 4014。

【官方群相关接口覆盖清单】
  群信息   GET  /v2/groups/{g}/info、/bot_state
  消息     POST /v2/groups/{g}/messages（文本/Markdown/富媒体/图文卡片/键盘按钮/@全体）
           DELETE /v2/groups/{g}/messages/{msg_id}
           POST /v2/users/{u}/messages（用群 msg_id 私聊回复发送者）
  富媒体   POST /v2/groups/{g}/files、/upload_prepare、/upload_part_finish + 分片 PUT
  禁言     GET|POST /v2/groups/{g}/restrict_chat_setting
  入群     GET /v2/groups/{g}/join_request_list
           POST /v2/groups/{g}/approval_join_request/{member_openid}
  策略     POST|GET|PATCH|DELETE /v2/groups/join_approval_strategy...
           /execute、/whitelist_users
  成员*    GET /v2/groups/{g}/members、/members/{m}
           POST /v2/groups/{g}/batch_remove_members
           GET|POST /v2/groups/{g}/member_blacklist
  面板     GET|POST /v2/panels、GET|PUT|DELETE /v2/panels/{id}、PUT .../{id}/target
  菜单*    GET|PUT /v2/menu（仅 C2C 单聊场景生效）
  互动     PUT /interactions/{interaction_id}
  用户     GET /v2/users/{u}/info
  * 标记：成员/黑名单为「内邀白名单」能力，未开通返回 11253；菜单是全局配置。

【明确不伪造的能力】全员禁言写入、修改群资料、群公告/精华/头衔/群文件/邀请/退群、
设管理员、合并转发——官方 v2 未开放，调用会给出明确说明而不是假装成功。

接口依据：QQ 机器人 OpenAPI v2（bot.qq.com/wiki/develop/api-v2），
含 2026-09-03 群成员管理、10-26 @全体、10-28 图文卡片、11-17 被动回复放宽等变更。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Protocol, Sequence

__all__ = [
    "QQBotError", "QQAPIError", "PermissionDenied", "BotNotAdmin",
    "CapabilityNotOpened", "BadCommand", "UnsupportedCapability",
    "AppTokenProvider", "AiohttpTransport", "GroupAdminAPI",
    "GroupEvent", "Button", "Keyboard", "build_approval_keyboard",
    "GroupCommandHandler", "InteractionHandler",
    "AutoModerator", "WelcomeService", "JoinApprovalService",
    "parse_duration",
    "INTENT_GROUP_AND_C2C", "INTENT_GROUP_MEMBER", "INTENT_INTERACTION",
]

BASE_URL = "https://api.bot.qq.com"
CST = timezone(timedelta(hours=8))
ADMIN_ROLES = frozenset({"admin", "owner"})
_MAX_MUTE = timedelta(days=30)

# 给框架侧配置 intents 用；本模块不建连接
INTENT_GROUP_MEMBER = 1 << 24
INTENT_GROUP_AND_C2C = 1 << 25
INTENT_INTERACTION = 1 << 26

AT_EVERYONE = "<qqbot-at-everyone />"
log = logging.getLogger(__name__)


# ────────────────────────────── 异常 ──────────────────────────────

class QQBotError(Exception):
    """功能层统一异常基类。"""


class QQAPIError(QQBotError):
    def __init__(self, err_code: Any, message: str, trace_id: str = "",
                 http_status: int | None = None) -> None:
        self.err_code, self.message = err_code, message
        self.trace_id, self.http_status = trace_id, http_status
        super().__init__(f"[{err_code}] {message} (http={http_status}, trace={trace_id})")


class CapabilityNotOpened(QQAPIError):
    """接口未对当前机器人开放（典型 err_code=11253，需平台白名单/群管能力）。"""


class UnsupportedCapability(QQBotError):
    """官方 v2 根本没开放该能力，不伪造执行结果。"""


class PermissionDenied(QQBotError):
    """指令发起人不是群主/管理员。"""


class BotNotAdmin(QQBotError):
    """机器人在该群不是管理员/群主。"""


class BadCommand(QQBotError):
    """指令参数不合法。"""


# ────────────────────────── 可替换的传输层 ──────────────────────────

class HttpTransport(Protocol):
    async def request(self, method: str, url: str, *,
                      headers: dict[str, str] | None = None,
                      params: dict[str, Any] | None = None,
                      body: dict[str, Any] | None = None) -> tuple[int, Any]: ...

    async def aclose(self) -> None: ...


class AiohttpTransport:
    """默认传输实现；传入框架已有的 ClientSession 则复用，不负责关闭它。"""

    def __init__(self, session: Any | None = None, *, base_url: str = BASE_URL,
                 timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._session = session
        self._owns_session = session is None
        self._timeout = timeout

    async def _s(self) -> Any:
        if self._session is None or getattr(self._session, "closed", False):
            import aiohttp
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._timeout))
            self._owns_session = True
        return self._session

    async def request(self, method: str, url: str, *,
                      headers: dict[str, str] | None = None,
                      params: dict[str, Any] | None = None,
                      body: dict[str, Any] | None = None) -> tuple[int, Any]:
        s = await self._s()
        full = url if url.startswith("http") else self.base_url + url
        async with s.request(method, full, headers=headers, params=params,
                             json=body) as resp:
            raw = await resp.text()
            data: Any = {}
            if raw.strip():
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    data = {"_raw": raw}
            return resp.status, data

    async def put_raw(self, url: str, data: bytes,
                      headers: dict[str, str] | None = None) -> int:
        """分片上传到预签名 URL：二进制 PUT，非 JSON。"""
        s = await self._s()
        async with s.put(url, data=data, headers=headers) as resp:
            return resp.status

    async def aclose(self) -> None:
        if (self._owns_session and self._session is not None
                and not getattr(self._session, "closed", False)):
            await self._session.close()


# ────────────────────────── access_token ──────────────────────────

TokenProvider = Callable[[], Awaitable[str]]


class AppTokenProvider:
    """POST /app/getAppAccessToken，有效期 7200s，提前 60s 并发安全地刷新。"""

    def __init__(self, app_id: str, client_secret: str,
                 transport: HttpTransport, *, refresh_ahead: int = 60) -> None:
        self.app_id, self.client_secret = app_id, client_secret
        self._transport, self._ahead = transport, refresh_ahead
        self._token: str | None = None
        self._expire_at = 0.0
        self._lock = asyncio.Lock()

    async def __call__(self) -> str:
        if self._token and time.monotonic() < self._expire_at - self._ahead:
            return self._token
        async with self._lock:
            if self._token and time.monotonic() < self._expire_at - self._ahead:
                return self._token
            status, data = await self._transport.request(
                "POST", "/app/getAppAccessToken",
                headers={"Content-Type": "application/json; charset=utf-8"},
                body={"appId": self.app_id, "clientSecret": self.client_secret},
            )
            data = data if isinstance(data, dict) else {}
            code = data.get("code", data.get("err_code"))
            token = data.get("access_token")
            if status >= 400 or code not in (None, 0, "0") or not token:
                raise QQAPIError(code, data.get("message", "获取 access_token 失败"),
                                 data.get("trace_id", ""), status)
            self._token = token
            self._expire_at = time.monotonic() + int(data.get("expires_in", 7200))
            log.info("QQ access_token 已刷新，有效期 %ss", data.get("expires_in", 7200))
            return token


# ────────────────────────── 按钮 / 键盘 ──────────────────────────

@dataclass
class Button:
    """官方 keyboard 内联按钮。data 会原样出现在 INTERACTION_CREATE 的
    data.resolved.button_data 中，建议直接放指令文本。"""

    label: str
    data: str
    button_id: str = ""
    style: int = 1
    visited_label: str = ""
    click_limit: int = 1
    action_type: int = 2
    permission_type: int = 2
    specify_role_ids: list[str] = field(default_factory=list)
    specify_user_ids: list[str] = field(default_factory=list)
    reply: bool = True
    enter: bool = True
    at_bot_show_channel_list: bool = False

    def to_dict(self) -> dict[str, Any]:
        render: dict[str, Any] = {"label": self.label, "style": self.style}
        if self.visited_label:
            render["visited_label"] = self.visited_label
        return {
            "id": self.button_id or
                  "btn_" + hashlib.md5(self.data.encode("utf-8")).hexdigest()[:12],
            "render_data": render,
            "action": {
                "type": self.action_type,
                "permission": {
                    "type": self.permission_type,
                    "specify_role_ids": self.specify_role_ids,
                    "specify_user_ids": self.specify_user_ids,
                },
                "click_limit": self.click_limit,
                "data": self.data,
                "at_bot_show_channel_list": self.at_bot_show_channel_list,
                "reply": self.reply,
                "enter": self.enter,
            },
        }


class Keyboard:
    """keyboard 构造器。传 template_id 走官方模板；否则用 row() 自定义布局。"""

    def __init__(self, template_id: str | None = None) -> None:
        self.template_id = template_id
        self.rows: list[list[Button]] = []

    def row(self, *buttons: Button) -> "Keyboard":
        if buttons:
            self.rows.append(list(buttons))
        return self

    def build(self) -> dict[str, Any]:
        if self.template_id:
            return {"id": self.template_id}
        return {"content": {"rows": [
            {"buttons": [b.to_dict() for b in row]} for row in self.rows
        ]}}


def build_approval_keyboard(member_openid: str, *,
                            approve_label: str = "✅ 通过",
                            reject_label: str = "❌ 拒绝") -> dict[str, Any]:
    """入群审批双按钮；按钮 data 就是指令，交由 InteractionHandler 复用指令管道。"""
    return (
        Keyboard()
        .row(
            Button(approve_label, f"/approve {member_openid}", button_id="join_ok"),
            Button(reject_label, f"/approve {member_openid} decline",
                   button_id="join_no", style=0),
        )
        .build()
    )


# ────────────────────────── OpenAPI v2 全量封装 ──────────────────────────

@dataclass
class GroupAdminAPI:
    """群管理接口集合。所有方法都是 async，可被框架任意协程直接调用。"""

    app_id: str = ""
    client_secret: str = ""
    token_provider: TokenProvider | None = None
    transport: HttpTransport | None = None
    session: Any | None = None
    base_url: str = BASE_URL
    _role_cache: dict[str, tuple[float, str]] = field(default_factory=dict, repr=False)
    _role_cache_ttl: float = 60.0

    def __post_init__(self) -> None:
        if self.transport is None:
            self.transport = AiohttpTransport(self.session, base_url=self.base_url)
        if self.token_provider is None:
            if not self.app_id or not self.client_secret:
                raise ValueError("需要 app_id/client_secret，或注入 token_provider")
            assert self.transport is not None
            self.token_provider = AppTokenProvider(
                self.app_id, self.client_secret, self.transport)

    async def _token(self) -> str:
        assert self.token_provider is not None
        return await self.token_provider()

    async def _call(self, method: str, path: str, *,
                    params: dict[str, Any] | None = None,
                    body: dict[str, Any] | None = None) -> Any:
        assert self.transport is not None
        headers = {
            "Authorization": f"QQBot {await self._token()}",
            "Content-Type": "application/json; charset=utf-8",
        }
        status, data = await self.transport.request(
            method, path, headers=headers, params=params, body=body)
        if isinstance(data, dict):
            # 官方：成功直接返回业务数据；失败看 err_code，不要看 message
            code = data.get("err_code", data.get("code"))
            if status >= 400 or code not in (None, 0, "0"):
                msg = str(data.get("message", ""))
                if str(code) == "11253":
                    raise CapabilityNotOpened(
                        code, msg or "该能力需平台白名单/群管内邀权限，请联系平台运营开通",
                        data.get("trace_id", ""), status)
                raise QQAPIError(code, msg or "OpenAPI 调用失败",
                                 data.get("trace_id", ""), status)
        return data

    async def request(self, method: str, path: str, *,
                      params: dict[str, Any] | None = None,
                      body: dict[str, Any] | None = None) -> Any:
        """未封装接口的直通入口（官方后续新增接口可直接调），带同样鉴权与判错。"""
        return await self._call(method, path, params=params, body=body)

    async def aclose(self) -> None:
        if self.transport is not None:
            await self.transport.aclose()

    # ——— 群状态 ———

    async def get_group_info(self, group_openid: str) -> dict[str, Any]:
        """响应字段：group_openid/group_name/group_finger_memo/group_class_text/
        group_tags/group_member_num（注意是 group_member_num，不是 member_count）。"""
        return await self._call("GET", f"/v2/groups/{group_openid}/info")

    async def get_bot_state(self, group_openid: str, *, fresh: bool = False) -> dict[str, Any]:
        hit = self._role_cache.get(group_openid)
        if not fresh and hit and time.monotonic() < hit[0]:
            return {"member_role": hit[1]}
        try:
            state = await self._call("GET", f"/v2/groups/{group_openid}/bot_state")
        except CapabilityNotOpened:
            # 社区实测：bot_state 本身也可能未开通。降级为「未知」，把判定交给业务接口。
            return {"member_role": "unknown", "_degraded": True}
        role = str(state.get("member_role", "member"))
        self._role_cache[group_openid] = (
            time.monotonic() + self._role_cache_ttl, role)
        return state

    async def require_admin(self, group_openid: str, *, precheck: bool = True) -> None:
        """管理类接口调用前的统一预检。权限状态不一致时可 precheck=False 跳过。"""
        if not precheck:
            return
        state = await self.get_bot_state(group_openid)
        if state.get("_degraded"):
            return
        if state.get("member_role") not in ADMIN_ROLES:
            raise BotNotAdmin(
                "机器人需被设为该群管理员/群主（QQ 群设置 → 群机器人 → 设置权限）")

    # ——— 消息（全 msg_type + 按钮 + @全体 + event_id） ———

    async def send_group_message(
        self, group_openid: str, content: str | None = None, *,
        msg_type: int = 0,
        markdown: dict[str, Any] | None = None,
        media: dict[str, Any] | None = None,
        card: dict[str, Any] | None = None,
        keyboard: dict[str, Any] | None = None,
        msg_id: str | None = None,
        event_id: str | None = None,
        msg_seq: int = 1,
    ) -> dict[str, Any]:
        """发送群消息。msg_type: 0 文本 / 2 Markdown / 7 富媒体 / 8 图文卡片。
        msg_id（被动回复 60 分钟）与 event_id（互动/进群事件回复）二选一。"""
        body: dict[str, Any] = {"msg_type": msg_type}
        if msg_type == 0:
            body["content"] = content or ""
        elif msg_type == 2:
            body["markdown"] = markdown or {"content": content or ""}
        elif msg_type == 7:
            if not media:
                raise BadCommand("msg_type=7 需要 media={'file_info': ...}")
            body["media"] = media
        elif msg_type == 8:
            if not card:
                raise BadCommand("msg_type=8 需要 card")
            body["card"] = card
        if msg_id:
            body["msg_id"] = msg_id
            body["msg_seq"] = msg_seq
        if event_id:
            body["event_id"] = event_id
        if keyboard:
            body["keyboard"] = keyboard
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/messages", body=body)

    async def reply_text(self, ev: "GroupEvent", text: str, *,
                         msg_seq: int = 1) -> dict[str, Any]:
        return await self.send_group_message(
            ev.group_openid, text, msg_id=ev.msg_id, msg_seq=msg_seq)

    async def send_markdown(self, group_openid: str, text: str, *,
                            keyboard: dict[str, Any] | None = None,
                            msg_id: str | None = None,
                            event_id: str | None = None,
                            msg_seq: int = 1) -> dict[str, Any]:
        return await self.send_group_message(
            group_openid, msg_type=2, markdown={"content": text},
            keyboard=keyboard, msg_id=msg_id, event_id=event_id, msg_seq=msg_seq)

    async def send_buttons(self, group_openid: str, text: str,
                           keyboard: dict[str, Any] | Keyboard, *,
                           msg_id: str | None = None,
                           event_id: str | None = None,
                           msg_seq: int = 1) -> dict[str, Any]:
        """Markdown + 内联键盘按钮（用户强调的「按钮」入口）。"""
        kb = keyboard.build() if isinstance(keyboard, Keyboard) else keyboard
        return await self.send_markdown(
            group_openid, text, keyboard=kb,
            msg_id=msg_id, event_id=event_id, msg_seq=msg_seq)

    async def send_card(self, group_openid: str, title: str, description: str,
                        url: str, pic_url: str, *,
                        keyboard: dict[str, Any] | None = None,
                        msg_id: str | None = None,
                        event_id: str | None = None) -> dict[str, Any]:
        """图文卡片 msg_type=8；url/pic_url 必须 https。"""
        card = {"type": "tuwen", "content": {
            "title": title[:50], "description": description[:200],
            "url": url, "pic_url": pic_url,
        }}
        return await self.send_group_message(
            group_openid, msg_type=8, card=card, keyboard=keyboard,
            msg_id=msg_id, event_id=event_id)

    async def send_everyone(self, group_openid: str, text: str, *,
                            msg_id: str | None = None) -> dict[str, Any]:
        """@全体成员：需群管理员，每群每天仅 1 次。"""
        await self.require_admin(group_openid)
        return await self.send_group_message(
            group_openid, f"{AT_EVERYONE} {text}", msg_id=msg_id)

    async def send_media(self, group_openid: str, file_info: str, *,
                         keyboard: dict[str, Any] | None = None,
                         msg_id: str | None = None,
                         event_id: str | None = None) -> dict[str, Any]:
        return await self.send_group_message(
            group_openid, msg_type=7, media={"file_info": file_info},
            keyboard=keyboard, msg_id=msg_id, event_id=event_id)

    async def reply_event(self, group_openid: str, event_id: str,
                          text: str) -> dict[str, Any]:
        """按钮回调/进群事件的结果回复（event_id 被动回复通道）。"""
        return await self.send_group_message(
            group_openid, text, event_id=event_id)

    async def reply_group_sender_via_c2c(self, user_openid: str, text: str,
                                         group_msg_id: str, *,
                                         msg_seq: int = 1) -> dict[str, Any]:
        """用群消息 msg_id 私聊回复该消息发送者（2026-11-17 新增，需好友关系）。"""
        return await self._call(
            "POST", f"/v2/users/{user_openid}/messages",
            body={"msg_type": 0, "content": text,
                  "msg_id": group_msg_id, "msg_seq": msg_seq})

    async def recall_message(self, group_openid: str, message_id: str) -> None:
        """仅能撤回 2 分钟内的消息；机器人为管理员时可撤普通成员消息。"""
        await self._call(
            "DELETE", f"/v2/groups/{group_openid}/messages/{message_id}")

    # ——— 富媒体上传（URL / 二进制 / 分片） ———

    async def upload_group_file(self, group_openid: str, *,
                                file_type: int = 1,
                                url: str | None = None,
                                file_data: str | None = None,
                                upload_id: str | None = None,
                                file_name: str | None = None,
                                srv_send_msg: bool = False) -> dict[str, Any]:
        """POST /v2/groups/{g}/files。返回 file_uuid / file_info / ttl。
        file_info 有有效期，且群聊与单聊上传相互隔离，不可跨场景使用。"""
        body: dict[str, Any] = {"file_type": file_type, "srv_send_msg": srv_send_msg}
        for k, v in (("url", url), ("file_data", file_data),
                     ("upload_id", upload_id), ("file_name", file_name)):
            if v is not None:
                body[k] = v
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/files", body=body)

    async def upload_prepare(self, group_openid: str, *, file_type: int,
                             file_size: int, file_name: str,
                             md5: str | None = None, sha1: str | None = None,
                             md5_10m: str | None = None) -> dict[str, Any]:
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/upload_prepare",
            body={"file_type": file_type, "file_size": str(file_size),
                  "file_name": file_name,
                  **({"md5": md5} if md5 else {}),
                  **({"sha1": sha1} if sha1 else {}),
                  **({"md5_10m": md5_10m} if md5_10m else {})})

    async def upload_part_finish(self, group_openid: str, upload_id: str,
                                 part_index: int, block_size: int,
                                 md5: str) -> dict[str, Any]:
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/upload_part_finish",
            body={"upload_id": upload_id, "part_index": part_index,
                  "block_size": str(block_size), "md5": md5})

    async def upload_local_file(self, group_openid: str, data: bytes, *,
                                file_type: int = 1, file_name: str = "file.bin") -> dict[str, Any]:
        """本地文件分片上传全流程：prepare → 二进制 PUT → part_finish → 合并。
        需要 transport 实现 put_raw（内置 AiohttpTransport 已实现）。"""
        put_raw = getattr(self.transport, "put_raw", None)
        if put_raw is None:
            raise QQBotError(
                "分片上传需要注入的 transport 提供 put_raw(url, data: bytes) 方法")
        whole = hashlib.md5(data).hexdigest()
        prep = await self.upload_prepare(
            group_openid, file_type=file_type, file_size=len(data),
            file_name=file_name, md5=whole,
            sha1=hashlib.sha1(data).hexdigest(),
            md5_10m=hashlib.md5(data[:10002432]).hexdigest())
        upload_id = prep["upload_id"]
        block_size = int(prep.get("block_size") or 5 * 1024 * 1024)
        for part in prep.get("parts", []):
            idx = int(part["index"])
            size = int(part.get("block_size") or block_size)
            chunk = data[idx * block_size: idx * block_size + size]
            status = await put_raw(part["presigned_url"], chunk)
            if status >= 400:
                raise QQAPIError(status, f"分片 {idx} 上传失败")
            await self.upload_part_finish(
                group_openid, upload_id, idx, len(chunk),
                hashlib.md5(chunk).hexdigest())
        return await self.upload_group_file(
            group_openid, file_type=file_type, upload_id=upload_id,
            file_name=file_name, srv_send_msg=False)

    async def send_file_by_url(self, group_openid: str, url: str, *,
                               file_type: int = 1, msg_id: str | None = None,
                               event_id: str | None = None) -> dict[str, Any]:
        up = await self.upload_group_file(
            group_openid, file_type=file_type, url=url, srv_send_msg=False)
        return await self.send_media(
            group_openid, up["file_info"], msg_id=msg_id, event_id=event_id)

    # ——— 禁言 ———

    async def get_mute_setting(self, group_openid: str) -> dict[str, Any]:
        await self.require_admin(group_openid)
        return await self._call(
            "GET", f"/v2/groups/{group_openid}/restrict_chat_setting")

    async def get_global_mute_rules(self, group_openid: str) -> dict[str, Any]:
        """只读：全员禁言规则（none/always/schedule + 定时/周期规则）。"""
        return (await self.get_mute_setting(group_openid)).get("global_rule") or {}

    async def set_global_mute(self, group_openid: str, *args: Any,
                              **kwargs: Any) -> None:
        raise UnsupportedCapability(
            "官方 v2 的 POST /restrict_chat_setting 只支持 members 成员级禁言，"
            "未开放全员/定时禁言规则的写入；/muteall 只做查询，不伪造执行结果")

    @staticmethod
    def _rfc3339(delta: timedelta) -> str:
        delta = min(max(delta, timedelta(minutes=1)), _MAX_MUTE)
        return (datetime.now(CST) + delta).isoformat(timespec="seconds")

    async def mute_member(self, group_openid: str, member_openid: str,
                          duration: timedelta, *, op: str = "add",
                          precheck: bool = True) -> dict[str, Any]:
        """成员级禁言（最长 30 天）。只能操作普通成员。"""
        await self.require_admin(group_openid, precheck=precheck)
        item: dict[str, Any] = {"op": op, "member_openid": member_openid}
        if op != "del":
            item["mute_expire_at"] = self._rfc3339(duration)
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/restrict_chat_setting",
            body={"members": [item]})

    async def unmute_member(self, group_openid: str, member_openid: str,
                            *, precheck: bool = True) -> dict[str, Any]:
        await self.require_admin(group_openid, precheck=precheck)
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/restrict_chat_setting",
            body={"members": [{"op": "del", "member_openid": member_openid,
                               "mute_expire_at": ""}]})

    async def batch_mute(self, group_openid: str,
                         items: Sequence[dict[str, Any]], *,
                         precheck: bool = True) -> dict[str, Any]:
        """单次 ≤10 人；每项 {"op":"add","member_openid":...,"duration":timedelta}。"""
        if len(items) > 10:
            raise BadCommand("单次最多设置 10 个成员")
        await self.require_admin(group_openid, precheck=precheck)
        members: list[dict[str, Any]] = []
        for it in items:
            row = {"op": it.get("op", "add"), "member_openid": it["member_openid"]}
            if row["op"] != "del":
                row["mute_expire_at"] = self._rfc3339(
                    it.get("duration", timedelta(minutes=10)))
            members.append(row)
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/restrict_chat_setting",
            body={"members": members})

    # ——— 入群申请 ———

    async def list_join_requests(self, group_openid: str, *, cursor: str = "",
                                 limit: int = 20,
                                 precheck: bool = True) -> dict[str, Any]:
        await self.require_admin(group_openid, precheck=precheck)
        return await self._call(
            "GET", f"/v2/groups/{group_openid}/join_request_list",
            params={"cursor": cursor, "limit": min(limit, 100)})

    async def approve_join_request(self, group_openid: str, member_openid: str, *,
                                   op: str = "approve",
                                   join_request_id: str | None = None,
                                   reject_reason: str | None = None,
                                   add_to_member_blacklist: bool = False,
                                   precheck: bool = True) -> dict[str, Any]:
        """op: approve 通过 / decline 拒绝。"""
        await self.require_admin(group_openid, precheck=precheck)
        body: dict[str, Any] = {"op": op}
        if join_request_id:
            body["join_request_id"] = join_request_id
        if op == "decline":
            if reject_reason:
                body["reject_reason"] = reject_reason
            body["add_to_member_blacklist"] = add_to_member_blacklist
        return await self._call(
            "POST",
            f"/v2/groups/{group_openid}/approval_join_request/{member_openid}",
            body=body)

    async def find_join_request(self, group_openid: str,
                                member_openid: str) -> dict[str, Any] | None:
        cursor = ""
        for _ in range(5):
            page = await self.list_join_requests(group_openid, cursor=cursor, limit=100)
            for row in _extract_rows(page):
                if row.get("member_openid") == member_openid:
                    return row
            cursor = page.get("next_cursor") or ""
            if not cursor:
                break
        return None

    # ——— 入群自动审批策略 ———

    async def create_join_strategy(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/v2/groups/join_approval_strategy", body=payload)

    async def list_join_strategies(self, *, cursor: str = "",
                                   limit: int = 20) -> dict[str, Any]:
        return await self._call("GET", "/v2/groups/join_approval_strategy",
                                params={"cursor": cursor, "limit": min(limit, 100)})

    async def update_join_strategy(self, strategy_id: str,
                                   payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call(
            "PATCH", f"/v2/groups/join_approval_strategy/{strategy_id}", body=payload)

    async def delete_join_strategy(self, strategy_id: str) -> dict[str, Any]:
        return await self._call(
            "DELETE", f"/v2/groups/join_approval_strategy/{strategy_id}")

    async def execute_join_strategy(self, strategy_id: str) -> dict[str, Any]:
        """异步全量扫描，约 10 分钟完成，别当同步接口等结果。"""
        return await self._call(
            "POST", f"/v2/groups/join_approval_strategy/{strategy_id}/execute")

    async def strategy_whitelist(self, strategy_id: str, op: str,
                                 qq_numbers: Sequence[str]) -> dict[str, Any]:
        """白名单填 QQ 号（字符串，避免 JS 精度问题），不是 openid。
        单次 ≤10000，总上限 10 万。"""
        if len(qq_numbers) > 10000:
            raise BadCommand("单次最多 10000 个 QQ 号")
        return await self._call(
            "POST",
            f"/v2/groups/join_approval_strategy/{strategy_id}/whitelist_users",
            body={"op": op, "whitelist_users": [str(x) for x in qq_numbers]})

    # ——— 群成员 / 黑名单（内邀白名单能力，未开通 11253） ———

    async def list_members(self, group_openid: str, *, cursor: str = "") -> dict[str, Any]:
        return await self._call(
            "GET", f"/v2/groups/{group_openid}/members",
            params={"cursor": cursor})

    async def iter_members(self, group_openid: str, *, max_pages: int = 50
                           ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(max_pages):
            page = await self.list_members(group_openid, cursor=cursor)
            out.extend(page.get("members") or [])
            cursor = page.get("next_cursor") or ""
            if not cursor:
                break
        return out

    async def get_member_info(self, group_openid: str,
                              member_openid: str) -> dict[str, Any]:
        return await self._call(
            "GET", f"/v2/groups/{group_openid}/members/{member_openid}")

    async def batch_remove_members(self, group_openid: str,
                                   member_openids: Sequence[str]) -> dict[str, Any]:
        """踢人：单次 ≤20。除 11253 外还可能 40103011（WEB 端开关）/
        40103012（群主关闭操作权限），这两个是「双开关没开」，不是代码问题。"""
        if len(member_openids) > 20:
            raise BadCommand("单次最多移除 20 个成员")
        await self.require_admin(group_openid)
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/batch_remove_members",
            body={"member_openids": list(member_openids)})

    async def blacklist(self, group_openid: str, op: str,
                        member_openids: Sequence[str]) -> dict[str, Any]:
        """op: add / del，单次 ≤20 个 openid；目标仍在群中时无法加入黑名单。"""
        if len(member_openids) > 20:
            raise BadCommand("单次最多 20 个 openid")
        await self.require_admin(group_openid)
        return await self._call(
            "POST", f"/v2/groups/{group_openid}/member_blacklist",
            body={"op": op, "member_openids": list(member_openids)})

    async def get_blacklist(self, group_openid: str, *, cursor: str = "",
                            limit: int = 20) -> dict[str, Any]:
        await self.require_admin(group_openid)
        return await self._call(
            "GET", f"/v2/groups/{group_openid}/member_blacklist",
            params={"cursor": cursor, "limit": min(limit, 100)})

    # ——— 指令面板（群场景，按钮入口之一） ———

    async def list_panels(self, *, scope: str = "group", cursor: str = "",
                          limit: int = 20) -> dict[str, Any]:
        return await self._call("GET", "/v2/panels",
                                params={"scope": scope, "cursor": cursor,
                                        "limit": min(limit, 50)})

    async def get_panel(self, panel_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/v2/panels/{panel_id}")

    async def create_panel(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/v2/panels", body=payload)

    async def update_panel(self, panel_id: str,
                           panel: dict[str, Any]) -> dict[str, Any]:
        return await self._call("PUT", f"/v2/panels/{panel_id}",
                                body={"panel": panel})

    async def delete_panel(self, panel_id: str) -> dict[str, Any]:
        return await self._call("DELETE", f"/v2/panels/{panel_id}")

    async def update_panel_target(self, panel_id: str, op: str, *,
                                  group_openids: Sequence[str] = (),
                                  user_openids: Sequence[str] = ()) -> dict[str, Any]:
        body: dict[str, Any] = {"op": op}
        if group_openids:
            body["group_openids"] = list(group_openids)[:20]
        if user_openids:
            body["user_openids"] = list(user_openids)[:20]
        return await self._call("PUT", f"/v2/panels/{panel_id}/target", body=body)

    DEFAULT_GROUP_PANEL_ITEMS: Sequence[dict[str, Any]] = (
        {"type": "command", "name": "/help", "desc": "群管指令帮助"},
        {"type": "command", "name": "/info", "desc": "群信息与机器人状态", "only_admin": True},
        {"type": "command", "name": "/join", "desc": "待审批入群申请", "only_admin": True},
        {"type": "command", "name": "/mute", "desc": "禁言成员", "only_admin": True},
        {"type": "command", "name": "/unmute", "desc": "解除禁言", "only_admin": True},
        {"type": "command", "name": "/recall", "desc": "撤回消息", "only_admin": True},
        {"type": "command", "name": "/members", "desc": "群成员列表", "only_admin": True},
        {"type": "command", "name": "/muteall", "desc": "全员禁言状态", "only_admin": True},
    )
    PANEL_REMARK = "qq_group_admin_v2"

    async def sync_group_panel(self, group_openid: str, *,
                               items: Sequence[dict[str, Any]] | None = None,
                               target_type: str = "specific") -> str:
        """幂等同步群指令面板：按 remark 找自己的面板，有则 PUT 更新，无则 POST 创建。
        只管理带专属 remark 的面板，不覆盖其他面板。"""
        payload_items = list(items if items is not None
                             else self.DEFAULT_GROUP_PANEL_ITEMS)[:20]
        panel = {"items": payload_items, "remark": self.PANEL_REMARK}
        page = await self.list_panels(scope="group", limit=50)
        for rec in page.get("records") or []:
            pid = rec.get("panel_id")
            if not pid:
                continue
            detail = await self.get_panel(pid)
            if (detail.get("panel", {}).get("remark") == self.PANEL_REMARK
                    and group_openid in (detail.get("group_openids") or [])):
                await self.update_panel(pid, panel)
                return str(pid)
        created = await self.create_panel({
            "scope": "group", "target_type": target_type,
            "group_openids": [group_openid] if target_type == "specific" else [],
            "panel": panel,
        })
        return str(created.get("panel_id", ""))

    # ——— 全局自定义菜单（仅 C2C 生效，群管侧提供管理入口） ———

    async def get_menu(self) -> dict[str, Any]:
        return await self._call("GET", "/v2/menu")

    async def set_menu(self, menu: dict[str, Any]) -> dict[str, Any]:
        return await self._call("PUT", "/v2/menu", body={"menu": menu})

    # ——— 互动回调 ———

    async def ack_interaction(self, interaction_id: str, *,
                              code: int = 0) -> dict[str, Any]:
        """PUT /interactions/{id}。code: 0 成功 / 1 失败 / 2 频繁 /
        3 重复 / 4 无权限 / 5 仅管理员。同一 id 只能回应一次。"""
        return await self._call("PUT", f"/interactions/{interaction_id}",
                                body={"code": code})

    # ——— 用户基本信息（2026-11-16 新增，可用于昵称补全） ———

    async def get_user_info(self, user_openid: str) -> dict[str, Any]:
        return await self._call("GET", f"/v2/users/{user_openid}/info")


# ────────────────────────── 事件模型 ──────────────────────────

@dataclass(frozen=True)
class GroupEvent:
    event_id: str          # 事件最外层 id（event_id 被动回复用）
    msg_id: str            # d.id，被动回复 / 撤回用
    group_openid: str
    content: str           # 已由平台去掉 @机器人 前缀
    author_openid: str
    author_role: str
    author_name: str
    mentions: list[dict[str, Any]]
    timestamp: str
    event_type: str
    raw: dict[str, Any]

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "GroupEvent":
        """兼容整个事件包 {"id":...,"op":0,"t":...,"d":{...}} 或直接传 d。"""
        d = payload.get("d", payload) if isinstance(payload.get("d"), dict) else payload
        author = d.get("author") or {}
        return cls(
            event_id=str(payload.get("id", "")),
            msg_id=str(d.get("id", "")),
            group_openid=str(d.get("group_openid", "")),
            content=str(d.get("content", "")).strip(),
            author_openid=str(author.get("member_openid") or author.get("id") or ""),
            author_role=str(author.get("member_role", "member")),
            author_name=str(author.get("member_nickname") or author.get("username") or ""),
            mentions=list(d.get("mentions") or []),
            timestamp=str(d.get("timestamp", "")),
            event_type=str(payload.get("t", "")),
            raw=payload,
        )


_DURATION_RE = re.compile(r"^(\d+)\s*([smhd])$", re.I)
_OPENID_RE = re.compile(r"^[0-9A-Za-z_\-]{16,}$")


def parse_duration(text: str, *,
                   default: timedelta = timedelta(minutes=10)) -> timedelta:
    """支持 30s / 10m / 2h / 1d；留空用默认值；上限 30 天。"""
    if not text:
        return default
    m = _DURATION_RE.match(text.strip())
    if not m:
        raise BadCommand("时长格式：10m / 2h / 1d（最长 30d）")
    n, unit = int(m.group(1)), m.group(2).lower()
    delta = timedelta(**{{
        "s": "seconds", "m": "minutes", "h": "hours", "d": "days",
    }[unit]: n})
    if delta > _MAX_MUTE:
        raise BadCommand("单次禁言最长 30 天")
    return delta


def _extract_rows(page: dict[str, Any]) -> list[dict[str, Any]]:
    """兼容入群申请列表外层字段命名（官方详情页为 list）。"""
    for key in ("list", "join_requests", "requests", "group_join_requests"):
        if isinstance(page.get(key), list):
            return page[key]
    for value in page.values():
        if isinstance(value, list):
            return value
    return []


class _Deduper:
    """相同 msg_id / interaction_id 可能被平台重复推送，做 TTL 去重。"""

    def __init__(self, ttl: float = 300.0) -> None:
        self.ttl = ttl
        self._seen: dict[str, float] = {}

    def seen(self, key: str) -> bool:
        now = time.monotonic()
        if len(self._seen) > 2048:
            self._seen = {k: v for k, v in self._seen.items() if now < v}
        if not key:
            return False
        if self._seen.get(key, 0) > now:
            return True
        self._seen[key] = now + self.ttl
        return False


# ────────────────────────── 指令功能 ──────────────────────────

HELP_TEXT = """🤖 群管指令（管理类需群主/管理员，机器人需为管理员）
/help              帮助
/info              群信息 + 机器人权限状态
/join              待审入群申请（带✅通过/❌拒绝按钮）
/approve <openid> [decline]   审批入群申请
/mute @成员 10m    禁言（1m~30d，默认 10m）
/unmute @成员      解除禁言
/muteall           查询全员禁言规则（官方未开放写入）
/recall <消息ID>   撤回 2 分钟内消息
/kick <openid>     移出成员（内邀能力）
/members [openid]  成员列表/成员详情（内邀能力）
/blacklist add|del <openid>  群黑名单
/strategies        入群自动审批策略
/panel             同步本群指令面板（含按钮入口）
/menu              查看全局自定义菜单（仅 C2C）
/everyone <文本>   @全体成员（每群每天 1 次）
/media <https URL> 发送网络图片
/card 标题|描述|https链接|https图片  图文卡片
/buttons           发一张带按钮的演示卡片
注：点按钮走 INTERACTION_CREATE → 指令管道，需订阅 1<<26。"""


class GroupCommandHandler:
    """把 GROUP_AT_MESSAGE_CREATE / GROUP_MESSAGE_CREATE 的整包（或 d）丢进 dispatch。"""

    def __init__(self, api: GroupAdminAPI, *, prefix: str = "/",
                 dedupe_ttl: float = 300.0,
                 extra_admins: Iterable[str] = ()) -> None:
        self.api = api
        self.prefix = prefix
        self.extra_admins = set(extra_admins)
        self._deduper = _Deduper(dedupe_ttl)

    async def dispatch(self, payload: dict[str, Any]) -> None:
        ev = GroupEvent.from_payload(payload)
        if not ev.group_openid or not ev.msg_id:
            return
        if self._deduper.seen(ev.msg_id):
            return
        if not ev.content.startswith(self.prefix):
            return
        await self.dispatch_text(
            ev.content, group_openid=ev.group_openid, msg_id=ev.msg_id,
            author_openid=ev.author_openid, author_role=ev.author_role,
            mentions=ev.mentions, event_id=ev.event_id)

    async def dispatch_text(self, text: str, *, group_openid: str,
                            msg_id: str = "", event_id: str = "",
                            author_openid: str = "", author_role: str = "member",
                            mentions: list[dict[str, Any]] | None = None,
                            msg_seq: int = 1) -> None:
        """供按钮回调 / 指令面板 / 定时任务复用的文本指令入口。"""
        ctx = _CmdContext(
            api=self.api, group_openid=group_openid, msg_id=msg_id,
            event_id=event_id, msg_seq=msg_seq, author_openid=author_openid,
            author_role=author_role, mentions=mentions or [],
            extra_admins=self.extra_admins, prefix=self.prefix,
        )
        try:
            await self._run(ctx, text.strip())
        except BadCommand as e:
            await ctx.reply(f"❌ {e}")
        except PermissionDenied:
            await ctx.reply("⛔ 仅群主 / 管理员可使用管理指令")
        except BotNotAdmin as e:
            await ctx.reply(f"⛔ {e}")
        except UnsupportedCapability as e:
            await ctx.reply(f"ℹ️ {e}")
        except CapabilityNotOpened as e:
            await ctx.reply(f"🔒 {e.message}")
        except QQAPIError as e:
            log.warning("群管理指令失败: %s", e)
            await ctx.reply(f"⚠️ 接口返回 {e.err_code}，请稍后重试")
        except Exception:
            log.exception("群管理指令异常")
            await ctx.reply("⚠️ 处理失败，请查看服务端日志")

    async def _run(self, ctx: "_CmdContext", text: str) -> None:
        parts = text.split()
        cmd, args = parts[0][len(self.prefix):].lower(), parts[1:]

        if cmd == "help":
            await ctx.reply(HELP_TEXT)
            return

        ctx.check_sender()

        if cmd == "info":
            info = await self.api.get_group_info(ctx.group_openid)
            state = await self.api.get_bot_state(ctx.group_openid, fresh=True)
            await ctx.reply(
                f"📋 群：{info.get('group_name', '-')}\n"
                f"成员数：{info.get('group_member_num', '-')}\n"
                f"简介：{info.get('group_finger_memo', '-')}\n"
                f"机器人角色：{state.get('member_role', '-')}\n"
                f"主动推送：{state.get('allow_proactive_msg', '-')}\n"
                f"接收设置：{state.get('recv_msg_setting', '-')}",
            )
            return

        if cmd in ("mute", "unmute"):
            target, mentioned = ctx.resolve_member(args[0] if args else None)
            if mentioned.get("member_role") in ADMIN_ROLES:
                raise BadCommand("官方接口不允许禁言群主 / 管理员")
            if target == ctx.author_openid:
                raise BadCommand("不能对自己执行该操作")
            if cmd == "mute":
                dur_token = next((a for a in args if _DURATION_RE.match(a)), "")
                dur = parse_duration(dur_token)
                await self.api.mute_member(ctx.group_openid, target, dur)
                await ctx.reply(f"🔇 已禁言 {mentioned.get('member_nickname') or target} "
                                f"至 {GroupAdminAPI._rfc3339(dur)}")
            else:
                await self.api.unmute_member(ctx.group_openid, target)
                await ctx.reply("🔊 已解除禁言")
            return

        if cmd == "muteall":
            rule = await self.api.get_global_mute_rules(ctx.group_openid)
            await ctx.reply(
                f"🔇 全员禁言模式：{rule.get('mode', 'none')}\n"
                f"定时规则 {len(rule.get('schedule_rules') or [])} 条 / "
                f"周期规则 {len(rule.get('recurring_rules') or [])} 条\n"
                "ℹ️ 官方 v2 只开放成员级禁言写入，全员规则仅可查询。")
            return

        if cmd == "recall":
            if not args:
                raise BadCommand("用法：/recall <消息ID>（取自消息事件 d.id）")
            await self.api.require_admin(ctx.group_openid)
            await self.api.recall_message(ctx.group_openid, args[0])
            await ctx.reply("🗑️ 已撤回")
            return

        if cmd == "join":
            page = await self.api.list_join_requests(ctx.group_openid, limit=20)
            rows = _extract_rows(page)
            if not rows:
                await ctx.reply("📭 暂无待审批入群申请")
                return
            lines = [f"📥 待审批 {len(rows)} 条（点按钮直接处理）："]
            for r in rows[:5]:
                lines.append(f"• {r.get('username', '-')} | {r.get('apply_at', '-')}\n"
                             f"  {r.get('member_openid', '-')}")
            kb = Keyboard()
            for r in rows[:5]:
                oid = str(r.get("member_openid", ""))
                if oid:
                    kb.row(
                        Button(f"✅ {str(r.get('username', '?'))[:6]}",
                               f"/approve {oid}", button_id=f"ok_{oid[:8]}"),
                        Button("❌ 拒绝", f"/approve {oid} decline",
                               button_id=f"no_{oid[:8]}", style=0),
                    )
            await ctx.reply_markdown("\n".join(lines), kb.build())
            return

        if cmd == "approve":
            target, _ = ctx.resolve_member(args[0] if args else None)
            op = "decline" if "decline" in [a.lower() for a in args[1:]] else "approve"
            row = await self.api.find_join_request(ctx.group_openid, target)
            reason = " ".join(a for a in args[1:] if a.lower() != "decline") or None
            await self.api.approve_join_request(
                ctx.group_openid, target, op=op,
                join_request_id=(row or {}).get("join_request_id"),
                reject_reason=reason)
            await ctx.reply(f"✅ 已{'拒绝' if op == 'decline' else '通过'}入群申请 {target[:8]}…")
            return

        if cmd == "kick":
            if not args:
                raise BadCommand("用法：/kick <member_openid> [openid...]")
            await self.api.batch_remove_members(ctx.group_openid, args[:20])
            await ctx.reply(f"👢 已移出 {len(args[:20])} 名成员")
            return

        if cmd == "members":
            if len(args) > 0 and _OPENID_RE.fullmatch(args[0]):
                m = await self.api.get_member_info(ctx.group_openid, args[0])
                await ctx.reply(f"👤 {m.get('username', '-')} | {m.get('member_role', '-')}\n"
                                f"入群：{m.get('joined_at', '-')}\nopenid：{args[0]}")
                return
            page = await self.api.list_members(ctx.group_openid)
            rows = page.get("members") or []
            await ctx.reply("👥 成员（首页）：\n" + (
                "\n".join(f"• {m.get('username', '-')} {m.get('member_role', '')}"
                          for m in rows[:20]) or "空"))
            return

        if cmd == "blacklist":
            if len(args) < 2 or args[0] not in ("add", "del"):
                raise BadCommand("用法：/blacklist add|del <openid> [openid...]")
            await self.api.blacklist(ctx.group_openid, args[0], args[1:])
            await ctx.reply("✅ 黑名单已更新")
            return

        if cmd == "strategies":
            page = await self.api.list_join_strategies(limit=20)
            rows = page.get("strategies") or []
            await ctx.reply("⚙️ 自动审批策略：\n" + (
                "\n".join(f"• {s.get('strategy_id')} {s.get('is_enable')} "
                          f"白名单{s.get('whitelist_user_count', 0)}"
                          for s in rows[:10]) or "无"))
            return

        if cmd == "panel":
            pid = await self.api.sync_group_panel(ctx.group_openid)
            await ctx.reply(f"📱 群指令面板已同步：{pid}\n"
                            "在输入框打 / 或 @机器人 即可拉起，管理项仅管理员可见。")
            return

        if cmd == "menu":
            menu = await self.api.get_menu()
            items = (menu.get("menu") or {}).get("items") or []
            await ctx.reply("📋 全局自定义菜单（仅 C2C 单聊生效）：\n" + (
                "\n".join(f"• {i.get('name')} [{i.get('type')}]" for i in items) or "未设置"))
            return

        if cmd == "everyone":
            if not args:
                raise BadCommand("用法：/everyone <通知内容>")
            await self.api.send_everyone(ctx.group_openid, " ".join(args),
                                         msg_id=ctx.msg_id or None)
            return

        if cmd == "media":
            if not args or not args[0].startswith("http"):
                raise BadCommand("用法：/media <https://图片URL>")
            await self.api.send_file_by_url(
                ctx.group_openid, args[0], msg_id=ctx.msg_id or None,
                event_id=ctx.event_id or None)
            return

        if cmd == "card":
            fields = " ".join(args).split("|")
            if len(fields) != 4 or not all(x.startswith("https://") for x in fields[2:]):
                raise BadCommand("用法：/card 标题|描述|https链接|https图片")
            await self.api.send_card(
                ctx.group_openid, *[x.strip() for x in fields],
                msg_id=ctx.msg_id or None, event_id=ctx.event_id or None)
            return

        if cmd == "buttons":
            kb = (Keyboard()
                  .row(Button("📋 群信息", "/info", button_id="demo_info"),
                       Button("📥 入群申请", "/join", button_id="demo_join"))
                  .row(Button("🔇 全员禁言状态", "/muteall", button_id="demo_mute")))
            await ctx.reply_markdown(
                "**群管快捷操作**\n点击下方按钮，回调会走 INTERACTION_CREATE → 指令管道。",
                kb.build())
            return

        raise BadCommand(f"未知指令 {cmd}，发送 /help 查看")


@dataclass
class _CmdContext:
    api: GroupAdminAPI
    group_openid: str
    msg_id: str = ""
    event_id: str = ""
    msg_seq: int = 1
    author_openid: str = ""
    author_role: str = "member"
    mentions: list[dict[str, Any]] = field(default_factory=list)
    extra_admins: set[str] = field(default_factory=set)
    prefix: str = "/"

    def check_sender(self) -> None:
        if (self.author_role not in ADMIN_ROLES
                and self.author_openid not in self.extra_admins):
            raise PermissionDenied()

    def resolve_member(self, token: str | None) -> tuple[str, dict[str, Any]]:
        if token and _OPENID_RE.fullmatch(token):
            return token, {}
        for m in self.mentions:
            if (m.get("member_openid") and not m.get("bot")
                    and not m.get("is_you") and m.get("scope") != "all"):
                return str(m["member_openid"]), m
        raise BadCommand("请 @目标成员，或直接给出 member_openid")

    async def reply(self, text: str) -> None:
        try:
            await self.api.send_group_message(
                self.group_openid, text,
                msg_id=self.msg_id or None, event_id=self.event_id or None,
                msg_seq=self.msg_seq)
        except Exception:
            log.exception("回复失败（msg_id/event_id 可能已过窗口）")

    async def reply_markdown(self, text: str, keyboard: dict[str, Any]) -> None:
        try:
            await self.api.send_group_message(
                self.group_openid, msg_type=2, markdown={"content": text},
                keyboard=keyboard,
                msg_id=self.msg_id or None, event_id=self.event_id or None,
                msg_seq=self.msg_seq)
        except Exception:
            log.exception("Markdown 回复失败（msg_id/event_id 可能已过窗口）")


# ────────────────────────── 按钮回调 ──────────────────────────

RoleResolver = Callable[[str, str], Awaitable[str]]  # (member_openid, group_openid) -> role


class InteractionHandler:
    """INTERACTION_CREATE → 先 ACK（3 秒超时）→ 把 button_data 当指令执行 → event_id 回结果。

    权限判定：互动事件不带 member_role，默认依次尝试
      1) 注入的 role_resolver（框架自己查角色，最准）
      2) extra_admins 白名单
      3) 内邀接口 get_member_info 读 member_role（未开通则退回普通成员）
    建议框架注入 role_resolver 或把管理员 openid 放进 extra_admins。
    """

    def __init__(self, api: GroupAdminAPI, *,
                 command_handler: GroupCommandHandler | None = None,
                 role_resolver: RoleResolver | None = None,
                 extra_admins: Iterable[str] = (),
                 ack_first: bool = True,
                 dedupe_ttl: float = 300.0) -> None:
        self.api = api
        self.cmd = command_handler or GroupCommandHandler(
            api, extra_admins=extra_admins)
        self.role_resolver = role_resolver
        self.extra_admins = set(extra_admins)
        self.ack_first = ack_first
        self._deduper = _Deduper(dedupe_ttl)

    async def dispatch(self, payload: dict[str, Any]) -> None:
        d = payload.get("d", payload) if isinstance(payload.get("d"), dict) else payload
        iid = str(d.get("id") or payload.get("id") or "")
        if not iid or self._deduper.seen(iid):
            return
        itype = int(d.get("type") or (d.get("data") or {}).get("type") or 0)
        resolved = (d.get("data") or {}).get("resolved") or {}
        button_data = str(resolved.get("button_data") or "")
        group_openid = str(d.get("group_openid") or "")
        member_openid = str(d.get("group_member_openid") or d.get("user_openid") or "")

        # 仅 type=11 消息按钮 / type=12 快捷菜单需要回调应答
        if itype not in (11, 12):
            return

        if self.ack_first:
            # 先应答再解析角色/执行业务，规避 3 秒超时；此时 code 只能先给 0
            await self._safe_ack(iid, 0)
            role = await self._resolve_role(member_openid, group_openid)
            if button_data and not self._allowed(role):
                await self._safe_event_reply(group_openid, iid,
                                             "⛔ 仅群主 / 管理员可点此按钮")
                return
        else:
            # 先判权限再应答，可用 code=5 精确表达「仅管理员操作」，但可能超时
            role = await self._resolve_role(member_openid, group_openid)
            code = 5 if (button_data and not self._allowed(role)) else 0
            await self._safe_ack(iid, code)
            if code:
                await self._safe_event_reply(group_openid, iid,
                                             "⛔ 仅群主 / 管理员可点此按钮")
                return

        if not button_data:
            return

        # button_data 就是指令文本，直接复用指令管道；结果用 event_id 回复
        if self.cmd.prefix and button_data.startswith(self.cmd.prefix):
            await self.cmd.dispatch_text(
                button_data, group_openid=group_openid,
                event_id=iid, author_openid=member_openid, author_role=role)
        else:
            # 非指令型按钮：只回显，业务由框架自行扩展
            await self._safe_event_reply(group_openid, iid,
                                         f"🔘 已收到按钮：{button_data}")

    def _allowed(self, role: str) -> bool:
        return role in ADMIN_ROLES

    async def _resolve_role(self, member_openid: str, group_openid: str) -> str:
        if self.role_resolver is not None:
            try:
                return await self.role_resolver(member_openid, group_openid)
            except Exception:
                log.exception("role_resolver 失败")
        if member_openid and member_openid in self.extra_admins:
            return "admin"
        if member_openid and group_openid:
            try:
                m = await self.api.get_member_info(group_openid, member_openid)
                return str(m.get("member_role", "member"))
            except (CapabilityNotOpened, QQAPIError, QQBotError):
                pass
        return "member"

    async def _safe_ack(self, iid: str, code: int) -> None:
        try:
            await self.api.ack_interaction(iid, code=code)
        except Exception:
            log.exception("互动 ACK 失败 interaction_id=%s", iid)

    async def _safe_event_reply(self, group_openid: str, iid: str,
                                text: str) -> None:
        if not group_openid:
            return
        try:
            await self.api.reply_event(group_openid, iid, text)
        except Exception:
            log.exception("互动结果回复失败")


# ────────────────────────── 可选自动化功能 ──────────────────────────

class AutoModerator:
    """关键词风控：命中即撤回（2 分钟内）+ 可选禁言 / 踢人（三振）。
    需要群主在 QQ 端开启「接收全量消息」才能收到 GROUP_MESSAGE_CREATE。"""

    def __init__(self, api: GroupAdminAPI,
                 patterns: Sequence[str | re.Pattern[str]], *,
                 mute_duration: timedelta = timedelta(minutes=10),
                 do_recall: bool = True, do_mute: bool = True,
                 kick_after: int = 0,
                 notice: str = "⚠️ 消息包含违规内容，已处理") -> None:
        self.api = api
        self.patterns = [re.compile(p, re.I) if isinstance(p, str) else p
                         for p in patterns]
        self.mute_duration = mute_duration
        self.do_recall, self.do_mute = do_recall, do_mute
        self.kick_after = kick_after
        self.notice = notice
        self._deduper = _Deduper()
        self._strikes: dict[str, int] = {}

    async def on_group_message(self, payload: dict[str, Any]) -> bool:
        ev = GroupEvent.from_payload(payload)
        if not ev.group_openid or self._deduper.seen(ev.msg_id):
            return False
        if not any(p.search(ev.content) for p in self.patterns):
            return False
        if ev.author_role in ADMIN_ROLES:      # 管理员豁免
            return False
        if self.do_recall and ev.msg_id:
            try:
                await self.api.recall_message(ev.group_openid, ev.msg_id)
            except QQAPIError as e:
                log.info("撤回失败（可能超 2 分钟）: %s", e.err_code)
        if self.do_mute and ev.author_openid:
            try:
                await self.api.mute_member(
                    ev.group_openid, ev.author_openid, self.mute_duration)
            except (BotNotAdmin, QQAPIError) as e:
                log.info("自动禁言跳过: %s", e)
        if self.kick_after and ev.author_openid:
            n = self._strikes.get(ev.author_openid, 0) + 1
            self._strikes[ev.author_openid] = n
            if n >= self.kick_after:
                try:
                    await self.api.batch_remove_members(
                        ev.group_openid, [ev.author_openid])
                    self._strikes.pop(ev.author_openid, None)
                except (CapabilityNotOpened, QQAPIError) as e:
                    log.info("三振踢人跳过（内邀能力未开通）: %s", e)
        try:
            await self.api.reply_text(ev, self.notice)
        except QQAPIError:
            pass
        return True


class WelcomeService:
    """GROUP_MEMBER_ADD → 欢迎语（需群主开启「机器人主动在群聊内发言」）。"""

    def __init__(self, api: GroupAdminAPI,
                 template: str = "🎉 欢迎 {name} 加入本群，请先阅读群公告～",
                 *, with_buttons: bool = True) -> None:
        self.api, self.template = api, template
        self.with_buttons = with_buttons

    async def on_member_add(self, payload: dict[str, Any]) -> None:
        d = payload.get("d", payload) if isinstance(payload.get("d"), dict) else payload
        group_openid = str(d.get("group_openid", ""))
        if not group_openid:
            return
        member = d.get("member") or {}
        name = (member.get("member_nickname") or d.get("username")
                or member.get("username") or "新成员")
        text = self.template.format(name=name)
        if self.with_buttons:
            kb = Keyboard().row(
                Button("📋 群信息", "/info", button_id="welcome_info"),
                Button("📖 帮助", "/help", button_id="welcome_help"),
            )
            await self.api.send_buttons(group_openid, text, kb)
        else:
            await self.api.send_group_message(group_openid, text)


class JoinApprovalService:
    """GROUP_JOIN_REQUEST → 自动审批，或发带按钮的审批卡片交人工点。
    rule=None 且 with_buttons=True 时只发卡片；rule 为 async (申请dict)->bool。"""

    def __init__(self, api: GroupAdminAPI, *,
                 rule: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
                 decline_reason: str = "未通过入群审核",
                 with_buttons: bool = True,
                 poll_fallback: bool = True) -> None:
        self.api, self.rule = api, rule
        self.decline_reason = decline_reason
        self.with_buttons = with_buttons
        self.poll_fallback = poll_fallback
        self._deduper = _Deduper()

    async def dispatch(self, payload: dict[str, Any]) -> None:
        await self.on_join_request(payload)

    async def on_join_request(self, payload: dict[str, Any]) -> None:
        d = payload.get("d", payload) if isinstance(payload.get("d"), dict) else payload
        group_openid = str(d.get("group_openid", ""))
        if not group_openid:
            return
        rid = str(d.get("join_request_id") or "")
        if rid and self._deduper.seen(rid):
            return
        row: dict[str, Any] | None = None
        if self.poll_fallback:
            # 部分框架适配器不转发 GROUP_JOIN_REQUEST，用列表轮询兜底（守 30 QPM）
            try:
                page = await self.api.list_join_requests(group_openid, limit=100)
                rows = _extract_rows(page)
                row = next((r for r in rows
                            if not rid or r.get("join_request_id") == rid), None) \
                    or (rows[0] if rows else None)
            except (CapabilityNotOpened, QQAPIError, BotNotAdmin) as e:
                log.info("申请列表轮询跳过: %s", e)
        row = row or d
        member_openid = str(row.get("member_openid") or d.get("member_openid") or "")
        if not member_openid:
            return

        if self.rule is not None:
            ok = await self.rule(row)
            await self.api.approve_join_request(
                group_openid, member_openid,
                op="approve" if ok else "decline",
                join_request_id=row.get("join_request_id") or rid or None,
                reject_reason=None if ok else self.decline_reason)
            return

        if self.with_buttons:
            text = (
                f"**📥 入群申请**\n"
                f"申请人：{row.get('username') or d.get('username') or '-'}\n"
                f"时间：{row.get('apply_at') or d.get('apply_at') or '-'}\n"
                f"来源：{row.get('apply_source') or d.get('apply_source') or '-'}\n"
                f"验证：{(row.get('verify_info') or {}).get('verify_message') or '-'}\n"
                f"openid：`{member_openid}`\n"
                "请群主 / 管理员点击下方按钮处理。"
            )
            await self.api.send_buttons(
                group_openid, text, build_approval_keyboard(member_openid))


# ────────────────────────── 项目内适配：复用框架的 token 与 httpx ──────────────────────────

class ProjectTransport:
    """把项目的 TokenManager 包成这个模块要的 HttpTransport。

    好处：不引入 aiohttp、不再单独取一次 access_token（和回复链路共用同一个）。
    """

    def __init__(self, tokens: Any, *, base_url: str = BASE_URL) -> None:
        self._tokens = tokens
        self.base_url = base_url.rstrip("/")

    async def request(self, method: str, url: str, *,
                      headers: dict[str, str] | None = None,
                      params: dict[str, Any] | None = None,
                      body: dict[str, Any] | None = None) -> tuple[int, Any]:
        full = url if url.startswith("http") else self.base_url + url
        resp = await self._tokens.request(
            method, full, headers=headers or {}, params=params, json=body)
        data: Any = {}
        raw = resp.text
        if raw.strip():
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"_raw": raw}
        return resp.status_code, data

    async def put_raw(self, url: str, data: bytes,
                      headers: dict[str, str] | None = None) -> int:
        # 预签名地址上传分片：不能带 QQBot 鉴权头，直接裸 PUT
        import httpx
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.put(url, content=data, headers=headers or {})
            return resp.status_code

    async def aclose(self) -> None:
        return None
