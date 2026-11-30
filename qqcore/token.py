"""
[D1] 凭证与 HTTP 客户端
官档：获取访问凭证  https://bot.qq.com/wiki/develop/api-v2/dev-prepare/access-token.html
       API 调用指南  https://bot.qq.com/wiki/develop/api-v2/dev-prepare/api-call-guide.html

职责边界：只管 token 与鉴权头，不碰业务。
关键事实（改这层前回来核对官档）：
  - POST /app/getAppAccessToken，body {"appId","clientSecret"}
  - expires_in 官方示例是字符串 "7200"，必须 Number() 兜底
  - 生命周期 7200s；有效期内重复获取返回同一个值，不会刷新
  - 过期前 60s 内再取才会拿到新 token，旧 token 在这 60s 内仍有效
  - HTTP 200 也可能是业务失败，必须按响应体 code 判断（100001 / 100016 / 100007）
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

REFRESH_AHEAD = 120  # 提前刷新窗口，给并发请求留余量


class TokenError(RuntimeError):
    pass


class TokenManager:
    def __init__(self, settings, client: httpx.AsyncClient | None = None) -> None:
        self.s = settings
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._token: str | None = None
        self._expire_at: float = 0.0
        self._lock = asyncio.Lock()   # single-flight：防止并发重复取 token

    async def get(self) -> str:
        if self._token and time.monotonic() < self._expire_at:
            return self._token
        async with self._lock:
            if self._token and time.monotonic() < self._expire_at:
                return self._token
            return await self._fetch()

    async def _fetch(self) -> str:
        r = await self._client.post(
            self.s.token_url,
            json={"appId": self.s.app_id, "clientSecret": self.s.app_secret},
            headers={"Content-Type": "application/json"},
        )
        r.raise_for_status()
        body = r.json()
        # 官档：失败时也可能返回 200 + {"code": ..., "message": ...}
        if "code" in body or "access_token" not in body:
            raise TokenError(f"getAppAccessToken 失败: {body}")
        token = body["access_token"]
        expires = int(body.get("expires_in", 7200))
        self._token = token
        self._expire_at = time.monotonic() + max(0, expires - REFRESH_AHEAD)
        return token

    def invalidate(self) -> None:
        """401 时调用，强制下次取新 token（只允许重试一次，由 sender 控制）。"""
        self._token = None
        self._expire_at = 0.0

    async def header(self) -> dict[str, str]:
        # 官档：Authorization: QQBot {ACCESS_TOKEN}
        return {"Authorization": f"QQBot {await self.get()}"}

    async def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        h = {**kw.pop("headers", {}), **await self.header()}
        return await self._client.request(method, url, headers=h, **kw)

    async def aclose(self) -> None:
        await self._client.aclose()
