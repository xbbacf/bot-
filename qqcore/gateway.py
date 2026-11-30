"""
[D2] WebSocket 网关生命周期
官档：WebSocket 方式      .../develop/api-v2/dev-prepare/event-emit/websocket.html
       事件订阅与通知      .../dev-prepare/interface-framework/event-emit.html

自研最容易写漏的就是这一层。状态机：
  取 WSS 接入点 → op10 Hello → op2 Identify → READY(session_id)
  → op1 心跳(带最新 s，首次 null) / op11 ACK
  → op7 Reconnect → op6 Resume(session_id, seq) → RESUMED
  → op9 Invalid Session → 清空 session 重新 Identify

关键事实（改这层前回来核对官档）：
  - token 字段格式 "QQBot {AccessToken}"
  - intents 只订阅已授权位；shard 用 [0,1] 即可无需分片
  - s 是下行消息序号，心跳要带客户端收到的最新 s
  - Resume 成功后会补发断连期间遗漏事件，业务层必须幂等
  - 断连短时间内 Resume，超时/失效则回退 Identify
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

import websockets

log = logging.getLogger("qqcore.gateway")

Dispatch = Callable[[dict], Awaitable[None]]


class Gateway:
    def __init__(self, settings, tokens, dispatch: Dispatch) -> None:
        self.s = settings
        self.tokens = tokens
        self.dispatch = dispatch

        self.session_id: str | None = None
        self.last_seq: int | None = None
        self._ws = None
        self._missed_ack = 0
        self._hb_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def _gateway_url(self) -> str:
        # 官档：「获取通用 WSS 接入点」返回形如 wss://api.bot.qq.com/websocket/
        r = await self.tokens.request("GET", self.s.api_base.rstrip("/") + "/gateway")
        r.raise_for_status()
        body = r.json()
        return body.get("url") or "wss://api.bot.qq.com/websocket/"

    async def run(self) -> None:
        """外层重连循环：指数退避，Resume 优先，失败回退 Identify。"""
        delay = 1.0
        while not self._stop.is_set():
            try:
                await self._once()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("网关断开：%r，%.1fs 后重连", e, delay)
                await self._cancel_heartbeat()
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)

    async def _once(self) -> None:
        url = await self._gateway_url()
        async with websockets.connect(url, ping_interval=None) as ws:
            self._ws = ws
            hello = json.loads(await ws.recv())
            if hello.get("op") != 10:
                raise RuntimeError(f"首包不是 Hello: {hello!r}")

            interval = hello["d"]["heartbeat_interval"] / 1000.0
            self._missed_ack = 0
            self._hb_task = asyncio.create_task(self._heartbeat(interval))

            token = f"QQBot {await self.tokens.get()}"
            if self.session_id:
                await self._send(6, {
                    "token": token,
                    "session_id": self.session_id,
                    "seq": self.last_seq,
                })
            else:
                await self._send(2, {
                    "token": token,
                    "intents": self.s.intents,
                    "shard": list(self.s.shard),
                    "properties": {"$os": "linux", "$browser": "qqcore", "$device": "qqcore"},
                })

            # 用 wait 竞争 recv 与心跳任务：心跳连续丢 ACK 时要能立刻中断接收循环，
            # 否则半开连接会一直挂在 recv 上，外层重连永远不触发。
            while True:
                recv_task = asyncio.create_task(ws.recv())
                done, _ = await asyncio.wait(
                    {recv_task, self._hb_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if self._hb_task in done:
                    recv_task.cancel()
                    await self._hb_task  # 把 heartbeat timeout 抛给外层重连
                raw = await recv_task
                await self._on_payload(json.loads(raw))

    async def _send(self, op: int, d) -> None:
        await self._ws.send(json.dumps({"op": op, "d": d}))

    async def _on_payload(self, p: dict) -> None:
        op, s = p.get("op"), p.get("s")
        if s is not None:
            self.last_seq = s

        if op == 0:  # Dispatch
            t, d = p.get("t"), p.get("d") or {}
            if t == "READY":
                self.session_id = d.get("session_id")
                log.info("READY session=%s", self.session_id)
            elif t == "RESUMED":
                log.info("RESUMED，补发事件开始")
            # 官档 payload 结构：{id, op, d, s, t}；把最外层 id 塞回 d 供归一化使用
            await self.dispatch({**p, "d": {**d, "_payload_id": p.get("id")}})
        elif op == 1:   # 服务端也可能下发心跳，需原样回一个 op1
            await self._send(1, self.last_seq)
        elif op == 7:   # Reconnect：断开走 Resume
            raise RuntimeError("server requested reconnect")
        elif op == 9:   # Invalid Session：会话失效，清空后重新 Identify
            self.session_id = None
            self.last_seq = None
            raise RuntimeError("invalid session, fallback to identify")
        elif op == 11:  # Heartbeat ACK
            self._missed_ack = 0
        elif op == 10:
            pass
        else:
            log.debug("未处理 opcode=%s", op)

    async def _heartbeat(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            if self._missed_ack >= 3:
                # 半开连接：连续 3 次没 ACK 判僵尸，主动断开让外层 Resume
                raise RuntimeError("heartbeat ACK timeout")
            self._missed_ack += 1
            await self._send(1, self.last_seq)

    async def _cancel_heartbeat(self) -> None:
        if self._hb_task:
            self._hb_task.cancel()
            self._hb_task = None

    def stop(self) -> None:
        self._stop.set()
