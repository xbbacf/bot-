"""
[D4] 事件归一化 ← 自研时唯一值得自己设计的层
官档：通用数据结构 .../dev-prepare/interface-framework/event-emit/payload.html
       互动事件     .../autogen/event/interaction_create.html
       群@机器人消息 .../autogen/event/group_at_message_create.html

WebSocket Dispatch 与 Webhook 回调使用同一套 payload 结构：
    {"id": event_id, "op": 0, "s": seq, "t": "EVENT_NAME", "d": {...}}
所以两种接入方式共用同一个 normalize()，业务层只认 Inbound，不认平台字段。

关键事实（改这层前回来核对官档）：
  - 被动回复锚点分两种：消息事件用 d.id（msg_id），互动回调用最外层 payload id（event_id）
  - d.id 在消息事件里是 msg_id；在互动事件里是 interaction_id
  - 目标标识全是 OpenID：user_openid / group_openid / member_openid
  - 群默认只有 @ 消息（GROUP_AT_MESSAGE_CREATE）；全量需群主在手机 QQ 手动开
  - 互动 type=11 消息按钮、12 单聊快捷菜单需要 PUT /interactions/{id} 回应
  - 相同 msg_id 可能重复推送，业务层必须按 event_id 去重
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Literal

log = logging.getLogger("qqcore.events")

Kind = Literal["c2c", "group", "interaction", "notice", "unknown"]

MESSAGE_EVENTS = {
    "C2C_MESSAGE_CREATE": "c2c",
    "GROUP_AT_MESSAGE_CREATE": "group",
    "GROUP_MESSAGE_CREATE": "group",
}


@dataclass
class Inbound:
    event_id: str                 # 最外层 payload id → 被动回复 event_id
    type: str                     # 事件名 t
    kind: Kind
    user_openid: str | None = None
    group_openid: str | None = None
    msg_id: str | None = None     # d.id（仅消息事件）
    content: str = ""
    attachments: list = field(default_factory=list)
    interaction_id: str | None = None
    interaction_type: int | None = None
    chat_type: int | None = None
    button_data: str | None = None
    seq: int | None = None
    # 群内角色：member / admin / owner（消息事件里才有，互动事件没有）
    user_role: str = "member"
    # 群消息里 @ 到的人（含 member_role），给群管指令定位目标用
    mentions: list = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @property
    def target(self) -> str | None:
        """发送接口路径里的 OpenID。

        注意：群里的按钮互动事件 kind 是 interaction，但同样要回群，
        所以这里只看有没有 group_openid，不能只看 kind。
        """
        return self.group_openid or self.user_openid

    @property
    def session_key(self) -> str:
        if self.kind == "group":
            return f"group:{self.group_openid}:{self.user_openid}"
        return f"c2c:{self.user_openid}"

    @property
    def needs_ack(self) -> bool:
        # 官档：仅 type=11 / 12 需要 PUT /interactions/{id}
        return self.kind == "interaction" and self.interaction_type in (11, 12)


def normalize(payload: dict) -> Inbound | None:
    if payload.get("op") != 0:
        return None
    t = payload.get("t") or ""
    d = payload.get("d") or {}
    base = dict(
        event_id=payload.get("id") or d.get("_payload_id") or "",
        type=t, seq=payload.get("s"), raw=payload,
        attachments=d.get("attachments") or [],
    )

    if t in MESSAGE_EVENTS:
        kind = MESSAGE_EVENTS[t]
        author = d.get("author") or {}
        # 群场景用 member_openid，单聊用 user_openid，两者不能混
        uid = (author.get("member_openid") or author.get("user_openid")
               if kind == "group" else author.get("user_openid"))
        return Inbound(
            **base,
            kind=kind,
            user_openid=uid,
            group_openid=d.get("group_openid"),
            msg_id=d.get("id"),
            content=d.get("content") or "",
            user_role=(author.get("member_role") or "member") if kind == "group" else "member",
            mentions=(d.get("mentions") or []) if kind == "group" else [],
        )

    if t == "INTERACTION_CREATE":
        data = (d.get("data") or {}).get("resolved") or {}
        chat_type = d.get("chat_type")
        return Inbound(
            **base,
            kind="interaction",
            interaction_id=d.get("id"),
            interaction_type=d.get("type"),
            chat_type=chat_type,
            user_openid=(d.get("user_openid") or d.get("group_member_openid")
                         or data.get("user_id")),
            group_openid=d.get("group_openid"),
            button_data=data.get("button_data"),
        )

    if t.startswith(("FRIEND_", "GROUP_ADD_ROBOT", "GROUP_DEL_ROBOT",
                     "C2C_MSG_", "GROUP_MSG_")):
        return Inbound(
            **base, kind="notice",
            user_openid=d.get("user_openid"),
            group_openid=d.get("group_openid"),
        )

    return Inbound(**base, kind="unknown")


class EventBus:
    """业务只往这里挂 handler；异常隔离，单个插件炸了不影响网关。"""

    def __init__(self) -> None:
        self._handlers: list[Callable[[Inbound], Awaitable[None]]] = []

    def on(self, fn: Callable[[Inbound], Awaitable[None]]):
        self._handlers.append(fn)
        return fn

    async def emit(self, payload: dict) -> None:
        ev = normalize(payload)
        if ev is None:
            return
        for h in self._handlers:
            try:
                await h(ev)
            except Exception:  # noqa: BLE001
                log.exception("handler %s 抛异常", getattr(h, "__name__", h))
