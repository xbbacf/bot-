"""
[D3] Webhook 验签 / 回调验证 / ACK
官档：安全和授权  https://bot.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/sign.html
       Webhook 方式 https://bot.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/webhook.html
       事件订阅与通知 https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/interface-framework/event-emit.html

关键事实（改这层前回来核对官档）：
  - 签名算法 Ed25519，密钥来自 Bot Secret（即 AppSecret）
  - seed：把 secret 反复拼接直到 >= 32 字节，再取前 32 字节
  - 验签消息 = X-Signature-Timestamp 字符串 + **原始 HTTP Body 字节**（不能重新序列化 JSON）
  - 头：X-Signature-Ed25519（64 字节签名 hex）、X-Signature-Timestamp
  - op=13 回调地址验证是**未签名**请求，需回 {"plain_token","signature"}，
    signature = 私钥对 event_ts + plain_token 的签名 hex
  - 普通事件回 op=12 ACK，不 ACK 平台会重投
  - op=0 Dispatch / op=12 HTTP Callback ACK / op=13 回调地址验证
  - 服务器部署必须「先验签 → 立即 ACK → 后台跑业务」：回调请求有超时，
    同步 await 大模型会触发平台重投；互动 ACK（3 秒）由后台任务第一步完成
  - 反代必须原样转发**原始 body 字节**与 X-Signature-* 头，不能重写 JSON

本文件已用官档示例向量校验过：
  secret=DG5g3B4j9X2KOErG, event_ts=1725442341,
  plain_token=Arq0D5A61EgUu4OxUvOp → signature 与官档给出的值完全一致。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Awaitable, Callable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

log = logging.getLogger("qqcore.webhook")

Dispatch = Callable[[dict], Awaitable[None]]


def seed_from_secret(secret: str) -> bytes:
    # 官档 Go 示例：for len(seed) < ed25519.SeedSize { seed = strings.Repeat(seed, 2) }
    # 等价于反复自拼到 >=32 再截断；注意是字节长度，不是字符数
    seed = secret.encode("utf-8")
    while len(seed) < 32:
        seed = seed + seed
    return seed[:32]


class Signer:
    def __init__(self, secret: str, tolerance: int = 300) -> None:
        self._sk = Ed25519PrivateKey.from_private_bytes(seed_from_secret(secret))
        self._pk = self._sk.public_key()
        self.tolerance = tolerance

    def sign_challenge(self, event_ts: str, plain_token: str) -> str:
        return self._sk.sign((event_ts + plain_token).encode("utf-8")).hex()

    def verify(self, sig_hex: str, timestamp: str, raw_body: bytes) -> bool:
        try:
            # 时间戳容差，防重放
            if abs(time.time() - int(timestamp)) > self.tolerance:
                return False
            sig = bytes.fromhex(sig_hex)
            if len(sig) != 64:
                return False
            self._pk.verify(sig, timestamp.encode("ascii") + raw_body)
            return True
        except (ValueError, InvalidSignature, UnicodeEncodeError):
            return False


def ack(code: int = 0) -> dict:
    """官档：op=12 HTTP Callback ACK，d=0 成功 / d=1 失败（平台可能重投）。"""
    return {"op": 12, "d": code}


def make_router(
    settings, signer: Signer, dispatch: Dispatch, *, background: bool = True
) -> APIRouter:
    """
    挂到任意 ASGI 应用上。必须用 Request.body() 取原始字节。

    background=True（服务器部署默认）：
        验签通过 → 立刻回 op12 → 业务在后台任务里跑。
        平台不会重投，所以幂等必须由 Store/Redis 兜底，且耗时任务要落队列。
    background=False：
        同步跑完业务再回 op12，异常回 d=1 让平台重投。适合本地联调，
        但接大模型/慢 DB 时会超过回调超时，服务器上不要用。
    """
    router = APIRouter()
    pending: set[asyncio.Task] = set()

    async def _run_in_background(p: dict) -> None:
        try:
            await dispatch(p)
        except Exception:  # noqa: BLE001
            log.exception("后台事件处理失败（平台已 ACK，不会重投，需靠日志/队列补偿）")

    def _spawn(p: dict) -> None:
        t = asyncio.create_task(_run_in_background(p))
        pending.add(t)                      # 强引用，防被 GC
        t.add_done_callback(pending.discard)

    @router.post(settings.webhook_path)
    async def callback(request: Request):
        raw = await request.body()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return JSONResponse({"error": "bad json"}, status_code=400)

        op = payload.get("op")

        # ① 回调地址验证：未签名，单独处理
        if op == 13:
            d = payload.get("d") or {}
            token, ts = d.get("plain_token"), str(d.get("event_ts", ""))
            if not token or not ts:
                return JSONResponse({"error": "bad challenge"}, status_code=400)
            return JSONResponse({
                "plain_token": token,
                "signature": signer.sign_challenge(ts, token),
            })

        # ② 普通事件：先验签，再派发
        if settings.verify_webhook:
            ok = signer.verify(
                request.headers.get("X-Signature-Ed25519", ""),
                request.headers.get("X-Signature-Timestamp", ""),
                raw,
            )
            if not ok:
                log.warning("验签失败，拒收回调")
                return JSONResponse({"error": "invalid signature"}, status_code=401)

        if op == 0:
            d = payload.get("d") or {}
            p = {**payload, "d": {**d, "_payload_id": payload.get("id")}}
            if background:
                _spawn(p)
                return JSONResponse(ack(0))
            try:
                await dispatch(p)
                return JSONResponse(ack(0))
            except Exception as e:  # noqa: BLE001
                log.exception("事件处理失败：%r（回 d=1 让平台重投）", e)
                return JSONResponse(ack(1))

        # 其余 op（如服务端心跳）验签后直接成功确认
        return JSONResponse(ack(0))

    return router
