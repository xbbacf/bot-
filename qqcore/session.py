"""
[D5] 会话状态与幂等
官档：消息收发概述 .../server-inter/message/overview.html（被动回复窗口与次数）
       互动事件     .../autogen/event/interaction_create.html（同一 interaction_id 只能回应一次）

平台不承诺「恰好一次」：相同 msg_id 可能重复推送、Webhook 不 ACK 会重投。
所以这层必须自己扛，且要放在业务之前。

生产化替换点：把 Store 换成 Redis
  - claim: SETNX event_key 1 EX 600
  - session: SET key json EX 300，点击时比对 version 防旧按钮重放
  - 多实例部署必须换，否则各进程各自去重会重复执行副作用
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Session:
    screen: str = "root"
    state: str = "IDLE"
    version: int = 0
    params: dict[str, Any] = field(default_factory=dict)
    expires_at: float = 0.0


class Store:
    def __init__(self, ttl: int = 300, dedupe_ttl: int = 600) -> None:
        self.ttl = ttl
        self.dedupe_ttl = dedupe_ttl
        self._seen: dict[str, float] = {}
        self._sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()

    async def claim(self, key: str) -> bool:
        """事件幂等。返回 False = 重复事件，业务应静默丢弃。"""
        async with self._lock:
            now = time.monotonic()
            for k, ts in list(self._seen.items()):
                if now - ts > self.dedupe_ttl:
                    del self._seen[k]
            if key in self._seen:
                return False
            self._seen[key] = now
            return True

    async def get(self, key: str) -> Session:
        async with self._lock:
            s = self._sessions.get(key)
            if s is None or s.expires_at < time.monotonic():
                s = Session()
                self._sessions[key] = s
            return s

    async def save(self, key: str, s: Session) -> None:
        async with self._lock:
            s.expires_at = time.monotonic() + self.ttl
            self._sessions[key] = s

    async def transition(self, key: str, *, screen: str, state: str,
                         bump_version: bool = True, **params) -> Session:
        """一次原子状态转移：版本号自增，旧消息上的按钮自动失效。"""
        async with self._lock:
            s = self._sessions.get(key)
            if s is None or s.expires_at < time.monotonic():
                s = Session()
            s.screen, s.state = screen, state
            s.params.update(params)
            if bump_version:
                s.version += 1
            s.expires_at = time.monotonic() + self.ttl
            self._sessions[key] = s
            return s
