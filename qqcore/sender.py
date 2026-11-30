"""
[D6] 发送护栏 / 互动 ACK
官档：消息收发概述   .../server-inter/message/overview.html
       发送单聊消息   .../autogen/api/v2_users_user_openid_messages.post.html
       发送群聊消息   .../autogen/api/v2_groups_group_openid_messages.post.html
       互动事件响应   .../autogen/api/interactions_interaction_id.put.html
       富媒体消息概述 .../server-inter/message/rich-media.html

三种投递模式（官档口径）：
  passive  带 event_id 或 msg_id + msg_seq，受回复窗口与次数限制
  active   不带任何被动关联字段，需已建立关系 + 主动消息权限，用户可在客户端关闭
  wakeup   仅 is_wakeup=true，仅单聊，互动召回按 4 个周期各 1 条

关键事实（改这层前回来核对官档）：
  - 单聊被动 60 分钟 / 最多 4 次；群聊 60 分钟 / 最多 5 次
  - 互动回调回复锚点用 event_id，不是 msg_id
  - 互动 ACK：PUT /interactions/{interaction_id} {"code":0}，仅 type=11/12，
    同一 id 只能回一次，指令回调类超时 3 秒 → 必须在任何业务调用之前完成
  - 频控：群 Bot 30 qpm（未认证）/60 qpm（认证），单关系 20 qpm，每群每天 1000 条
  - 富媒体上传单聊 /v2/users/{openid}/files 与群聊 /v2/groups/{openid}/files 不互通
  - 失败时 HTTP 可能仍是 200，必须按响应体 code 判断
  - 超时可能「平台已收到但响应丢了」→ 标 DeliveryUnknown，禁止盲目重发
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

import httpx

from .events import Inbound

log = logging.getLogger("qqcore.sender")

WINDOW = 60.0

RETRYABLE_CODES = {
    40034100,  # 主动消息超过频控
    40034004,  # 富媒体转存失败
    50055001, 50055006,  # 平台侧异常
}
FATAL_CODES = {
    40034101, 40054003,  # 机器人不在群
    40034105,  # 无主动消息权限
    40034128,  # 被动回复时间或次数超限
    40034005,  # msg_id 已过期
    40034024, 40034025, 40034026,  # msg_id / event_id 无效或过期
    40054005,  # msg_seq 重复去重
    40054010,  # 未报备 URL
    40054013,  # 用户拒收
    40034122, 40034123,  # 召回额度 / 不支持召回
}


@dataclass
class SendResult:
    ok: bool
    retryable: bool = False
    delivery_unknown: bool = False
    code: int | None = None
    reason: str = ""


class Guard:
    """滑动窗口双限流 + msg_seq 分配。生产换 Redis 原子脚本，多实例必须换。"""

    def __init__(self, bot_qpm: int, target_qpm: int, max_reply: int) -> None:
        self.bot_qpm, self.target_qpm, self.max_reply = bot_qpm, target_qpm, max_reply
        self._bot: deque[float] = deque()
        self._targets: dict[str, deque[float]] = defaultdict(deque)
        self._seq: dict[str, int] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _trim(dq: deque[float], now: float) -> None:
        while dq and now - dq[0] > WINDOW:
            dq.popleft()

    async def allow(self, target: str) -> bool:
        async with self._lock:
            now = time.monotonic()
            self._trim(self._bot, now)
            dq = self._targets[target]
            self._trim(dq, now)
            if len(self._bot) >= self.bot_qpm or len(dq) >= self.target_qpm:
                return False
            self._bot.append(now)
            dq.append(now)
            return True

    async def next_seq(self, anchor: str) -> int | None:
        async with self._lock:
            nxt = self._seq.get(anchor, 0) + 1
            if nxt > self.max_reply:
                return None
            self._seq[anchor] = nxt
            return nxt


class Sender:
    def __init__(self, settings, tokens, *, guard=None) -> None:
        self.s = settings
        self.tokens = tokens
        # guard 可平替成 RedisGuard（多 worker / 多容器部署）
        self.guard = guard or Guard(settings.bot_qpm, settings.target_qpm,
                                    settings.max_reply_per_event)

    # ---- ① 互动 ACK：必须是回调链路的第一个网络调用 ----
    async def ack_interaction(self, ev: Inbound) -> None:
        if not ev.needs_ack or not ev.interaction_id:
            return
        url = self.s.api_base.rstrip("/") + f"/interactions/{ev.interaction_id}"
        try:
            r = await self.tokens.request("PUT", url, json={"code": 0})
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            # 客户端会一直 loading 到超时；记录但别阻塞后续业务
            log.error("互动 ACK 失败 interaction_id=%s: %r", ev.interaction_id, e)

    # ---- ② 发送消息 ----
    async def send(
        self, ev: Inbound, *, text: str | None = None,
        markdown: dict | None = None, keyboard: dict | None = None,
        mode: str = "passive",
    ) -> SendResult:
        target = ev.target
        if not target:
            return SendResult(False, reason="缺少目标 OpenID")

        if not await self.guard.allow(target):
            return SendResult(False, True, reason="本地限流丢弃（不排队，互动回调只有 3 秒）")

        body: dict[str, Any] = {}
        if mode == "passive":
            # [D6·官档] 被动消息带事件里的 msg_id；只有按钮等互动回调才带 event_id。
            #   官方原文：「被动消息（回复用户）：带事件里的 msg_id；回复按钮等互动带 event_id」
            #   用错锚点平台直接 40034027「event_id 对应事件不能回复消息」。
            if ev.kind == "interaction":
                anchor = ev.event_id
                body["event_id"] = anchor
            else:
                anchor = ev.msg_id or ev.event_id
                body["msg_id"] = anchor
            seq = await self.guard.next_seq(anchor)
            if seq is None:
                return SendResult(False, reason="被动回复次数已用尽")
            body["msg_seq"] = seq
        elif mode == "wakeup":
            if ev.kind != "c2c":
                return SendResult(False, reason="wakeup 仅单聊可用")
            body["is_wakeup"] = True
        elif mode != "active":
            return SendResult(False, reason=f"未知投递模式 {mode}")

        if text is not None:
            body.update(msg_type=0, content=text)
        elif markdown is not None:
            body.update(msg_type=2, markdown=markdown)
        else:
            return SendResult(False, reason="text / markdown 至少给一个")

        if keyboard is not None:
            body["keyboard"] = keyboard

        # [D6·官档] 单聊与群聊端点不同，且都只认 OpenID
        # 群里的按钮互动 kind=interaction，但带 group_openid，必须走群端点
        if ev.group_openid:
            url = self.s.api_base.rstrip("/") + f"/v2/groups/{target}/messages"
        else:
            url = self.s.api_base.rstrip("/") + f"/v2/users/{target}/messages"

        return await self._post(url, body, retried=False)

    async def _post(self, url: str, body: dict, retried: bool) -> SendResult:
        try:
            r = await self.tokens.request("POST", url, json=body)
        except httpx.TimeoutException:
            # 平台可能已收到，不能盲目重发
            return SendResult(False, True, True, reason="请求超时，投递状态未知")
        except httpx.HTTPError as e:
            return SendResult(False, True, reason=f"网络错误 {e!r}")

        if r.status_code == 401 and not retried:
            self.tokens.invalidate()
            return await self._post(url, body, retried=True)
        if r.status_code == 429 or r.status_code >= 500:
            return SendResult(False, True, code=r.status_code, reason="平台限流/服务端错误")

        try:
            data = r.json()
        except ValueError:
            return SendResult(False, True, True, code=r.status_code,
                              reason="响应无法解析，投递状态未知")

        # HTTP 200 也可能是业务失败
        code = data.get("code")
        if code is not None:
            return SendResult(False, code in RETRYABLE_CODES, code=code,
                              reason=f"平台业务错误 {data.get('message', '')}")
        if not r.is_success:
            return SendResult(False, True, code=r.status_code, reason="HTTP 非 2xx")
        return SendResult(True)
