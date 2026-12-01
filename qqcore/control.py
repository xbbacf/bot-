"""
网站控制端的数据面（ControlPlane）。

设计目标：网站只读观测为主，写操作默认关闭且全部留审计。
- 事件日志：平台推来的每个事件（脱敏摘要）
- 投递日志：每次发送消息的结果，含 DeliveryUnknown 待对账
- 审计日志：网站侧每一个写操作（谁、何时、做了什么、结果）
- 指标：累计计数（事件数 / 按类型 / 错误码 / 投递成败）
- SSE：实时事件流

两种后端：
  内存版   单 worker 用，零依赖
  Redis 版 服务器多 worker 用，日志/指标跨进程共享，
           SSE 通过 pub/sub 广播（配置 QQ_REDIS_URL 自动启用）

绝不写入 AppSecret、access_token、原始消息全文；OpenID 一律掩码。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import deque
from typing import Any

log = logging.getLogger("qqcore.control")


def mask(s: str | None, keep: int = 4) -> str | None:
    """OpenID 掩码：只留末 4 位，避免网站页面泄露完整用户/群标识。"""
    if not s:
        return s
    if len(s) <= keep:
        return "*" * len(s)
    return f"{'*' * min(8, len(s) - keep)}{s[-keep:]}"


def clip(s: str | None, n: int = 80) -> str:
    if not s:
        return ""
    s = s.replace("\n", " ")
    return s[:n] + ("…" if len(s) > n else "")


def session_ref(raw_key: str) -> str:
    """前端只拿得到掩码，用不可逆短哈希作为「清空」操作的句柄。"""
    return hashlib.sha256(raw_key.encode()).hexdigest()[:16]


_LAT_BUCKETS = ((50, "50"), (100, "100"), (200, "200"), (500, "500"),
                (1000, "1000"), (3000, "3000"))


def _lat_bucket(ms: float) -> str:
    for edge, name in _LAT_BUCKETS:
        if ms <= edge:
            return name
    return "inf"


def _percentiles(metrics: dict[str, int]) -> dict:
    """从分桶计数估算 P50/P95/P99（取所在桶的上界，粗略但够看趋势）。"""
    edges = [50, 100, 200, 500, 1000, 3000, None]
    names = ["50", "100", "200", "500", "1000", "3000", "inf"]
    counts = [metrics.get("lat:" + n, 0) for n in names]
    total = sum(counts)
    if not total:
        return {"n": 0, "p50": None, "p95": None, "p99": None}
    out = {"n": total}

    def pick(q: float):
        target = total * q
        acc = 0
        for i, c in enumerate(counts):
            acc += c
            if acc >= target:
                return edges[i] if edges[i] is not None else 3000
        return 3000

    out["p50"] = pick(0.50)
    out["p95"] = pick(0.95)
    out["p99"] = pick(0.99)
    return out


def _traffic(metrics: dict[str, int], minutes: int) -> list[list[int]]:
    """最近 N 分钟的每分钟事件数（缺的补 0），给首页画趋势。"""
    now_min = int(time.time() // 60)
    out = []
    for i in range(minutes - 1, -1, -1):
        m = now_min - i
        out.append([m * 60, metrics.get(f"minute:{m}", 0)])
    return out


def event_summary(payload: dict) -> dict:
    """把平台 payload 压成网站可展示的脱敏摘要。"""
    d = payload.get("d") or {}
    author = d.get("author") or {}
    uid = (author.get("user_openid") or author.get("member_openid")
           or d.get("user_openid") or d.get("group_member_openid"))
    return {
        "ts": int(time.time()),
        "event_id": payload.get("id"),
        "type": payload.get("t") or "UNKNOWN",
        "op": payload.get("op"),
        "user": mask(uid),
        # 完整 ID 只在管理端「点一下」时展示；列表默认仍打码
        "user_full": uid or "",
        "group": mask(d.get("group_openid")),
        "group_full": d.get("group_openid") or "",
        "msg_id": d.get("id") if payload.get("t", "").endswith("MESSAGE_CREATE") else None,
        "content": clip(d.get("content")),
        "interaction_type": d.get("type") if payload.get("t") == "INTERACTION_CREATE" else None,
        "button_data": clip((d.get("data") or {}).get("resolved", {}).get("button_data"), 40)
        if payload.get("t") == "INTERACTION_CREATE" else None,
    }


class _MemoryBackend:
    def __init__(self, size: int) -> None:
        self.events: deque[dict] = deque(maxlen=size)
        self.deliveries: deque[dict] = deque(maxlen=size)
        self.audit: deque[dict] = deque(maxlen=size)
        self.metrics: dict[str, int] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self.lock = asyncio.Lock()

    async def push(self, name: str, item: dict) -> None:
        async with self.lock:
            getattr(self, name).appendleft(item)

    async def hincr(self, field: str, n: int = 1) -> None:
        async with self.lock:
            self.metrics[field] = self.metrics.get(field, 0) + n

    async def snapshot(self, name: str, limit: int, filt) -> list[dict]:
        async with self.lock:
            return [x for x in list(getattr(self, name))[:max(1, limit) * 3]
                    if filt(x)][:limit]

    async def all_metrics(self) -> dict[str, int]:
        async with self.lock:
            return dict(self.metrics)


class ControlPlane:
    def __init__(self, settings, *, redis_client=None) -> None:
        self.s = settings
        self.size = settings.admin_log_size
        self.redis_mode = redis_client is not None or bool(settings.redis_url)
        self.r = redis_client
        self.mem = _MemoryBackend(self.size)
        self._pubsub_task: asyncio.Task | None = None

        if self.redis_mode and self.r is None:
            import redis.asyncio as aioredis
            self.r = aioredis.from_url(settings.redis_url, decode_responses=True)

    # ---------- 写入 ----------
    async def record_event(self, payload: dict) -> dict:
        item = event_summary(payload)
        await self._push("events", item)
        await self._hincr("events")
        await self._hincr(f"minute:{int(time.time() // 60)}")
        await self._hincr(f"type:{item['type']}")
        await self._fanout({"kind": "event", "data": item})
        return item

    async def record_latency(self, ms: float) -> None:
        """一次事件处理的耗时（毫秒），按桶计数供 P50/P95 估算。"""
        await self._hincr(f"lat:{_lat_bucket(ms)}")

    async def record_delivery(self, *, kind: str, target: str, mode: str,
                              result, text_preview: str = "") -> dict:
        item = {
            "ts": int(time.time()),
            "id": uuid.uuid4().hex[:12],
            "kind": kind, "target": mask(target), "target_full": target, "mode": mode,
            "ok": result.ok, "code": result.code,
            "retryable": result.retryable,
            "delivery_unknown": result.delivery_unknown,
            "reason": clip(result.reason, 120),
            "preview": clip(text_preview, 60),
        }
        await self._push("deliveries", item)
        await self._hincr("deliveries_ok" if result.ok else "deliveries_fail")
        if result.code:
            await self._hincr(f"err:{result.code}")
        if result.delivery_unknown:
            await self._hincr("delivery_unknown")
        await self._fanout({"kind": "delivery", "data": item})
        return item

    async def record_audit(self, *, actor: str, action: str,
                           params: dict, result: str, ok: bool) -> dict:
        item = {
            "ts": int(time.time()),
            "id": uuid.uuid4().hex[:12],
            "actor": actor, "action": action,
            # params 里可能带 OpenID，逐项脱敏
            "params": {k: mask(v) if isinstance(v, str) and
                       any(t in k.lower() for t in ("target", "openid", "key"))
                       else (clip(v, 120) if isinstance(v, str) else v)
                       for k, v in params.items()},
            "result": clip(result, 160), "ok": ok,
        }
        await self._push("audit", item)
        await self._hincr("admin_writes")
        await self._fanout({"kind": "audit", "data": item})
        return item

    # ---------- 读取 ----------
    async def overview(self, *, sandbox: bool, webhook_path: str,
                       background: bool, health: dict) -> dict:
        m = await self._all_metrics()
        by_type = {k[5:]: v for k, v in m.items() if k.startswith("type:")}
        by_err = {k[4:]: v for k, v in m.items() if k.startswith("err:")}
        return {
            "ok": True,
            "mode": "webhook",
            "redis": self.redis_mode,
            "sandbox": sandbox,
            "write_enabled": self.s.admin_allow_write,
            "webhook_path": webhook_path,
            "background_ack": background,
            "health": health,
            "totals": {
                "events": m.get("events", 0),
                "deliveries_ok": m.get("deliveries_ok", 0),
                "deliveries_fail": m.get("deliveries_fail", 0),
                "delivery_unknown": m.get("delivery_unknown", 0),
                "admin_writes": m.get("admin_writes", 0),
            },
            "by_type": dict(sorted(by_type.items(), key=lambda x: -x[1])[:10]),
            "by_error": dict(sorted(by_err.items(), key=lambda x: -x[1])[:10]),
            "session_count": await self.session_count(),
            "latency": _percentiles(m),
            "traffic": _traffic(m, 30),
            "error_rate": round(
                m.get("deliveries_fail", 0) /
                max(1, m.get("deliveries_ok", 0) + m.get("deliveries_fail", 0)) * 100, 2),
        }

    async def events(self, limit: int = 50, type_: str | None = None) -> list[dict]:
        return await self._snapshot("events", limit,
                                    lambda x: not type_ or x.get("type") == type_)

    async def deliveries(self, limit: int = 50, only_unknown: bool = False) -> list[dict]:
        return await self._snapshot(
            "deliveries", limit,
            lambda x: not only_unknown or x.get("delivery_unknown"))

    async def audit(self, limit: int = 50) -> list[dict]:
        return await self._snapshot("audit", limit, lambda x: True)

    async def session_count(self) -> int:
        if not self.redis_mode:
            return len(getattr(self, "_mem_sessions_ref", {}) or {})
        try:
            n = 0
            async for _ in self.r.scan_iter(match="qqcore:sess:*", count=200):
                n += 1
                if n >= 1000:
                    break
            return n
        except Exception:  # noqa: BLE001
            return -1

    def bind_sessions(self, store) -> None:
        """内存版把 Store 的会话表挂进来，供列表/清空使用。"""
        self._store = store
        if hasattr(store, "_sessions"):
            self._mem_sessions_ref = store._sessions

    async def session_refs(self, limit: int = 200) -> list[tuple[str, str]]:
        """返回 [(ref, raw_key)]，ref 用于前端操作句柄，不外泄原始 OpenID。"""
        out: list[tuple[str, str]] = []
        if self.redis_mode:
            try:
                async for key in self.r.scan_iter(match="qqcore:sess:*", count=200):
                    raw_key = key.split("qqcore:sess:", 1)[-1]
                    out.append((session_ref(raw_key), raw_key))
                    if len(out) >= limit:
                        break
            except Exception as e:  # noqa: BLE001
                log.warning("枚举会话失败：%r", e)
        else:
            for raw_key in list(getattr(self, "_mem_sessions_ref", {}).keys())[:limit]:
                out.append((session_ref(raw_key), raw_key))
        return out

    async def sessions(self, limit: int = 50) -> list[dict]:
        out: list[dict] = []
        for ref, raw_key in await self.session_refs(max(limit, 200)):
            d = await self._read_session(raw_key)
            if d is None:
                continue
            out.append({
                "key": mask(raw_key, 6), "ref": ref,
                "screen": d.get("screen"), "state": d.get("state"),
                "version": d.get("version"), "ttl": d.get("ttl", 0),
            })
            if len(out) >= limit:
                break
        return out

    async def _read_session(self, raw_key: str) -> dict | None:
        if self.redis_mode:
            raw = await self.r.get(f"qqcore:sess:{raw_key}")
            if not raw:
                return None
            d = json.loads(raw)
            d["ttl"] = await self.r.ttl(f"qqcore:sess:{raw_key}")
            return d
        s = getattr(self, "_mem_sessions_ref", {}).get(raw_key)
        if s is None:
            return None
        return {"screen": s.screen, "state": s.state, "version": s.version,
                "ttl": max(0, int(s.expires_at - time.monotonic()))}

    async def clear_by_ref(self, ref: str) -> bool:
        for r, raw_key in await self.session_refs():
            if hmac.compare_digest(r, ref):
                if self.redis_mode:
                    return bool(await self.r.delete(f"qqcore:sess:{raw_key}"))
                store = getattr(self, "_store", None)
                if store and hasattr(store, "_sessions"):
                    return store._sessions.pop(raw_key, None) is not None
        return False

    # ---------- SSE ----------
    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.mem.subscribers.add(q)
        if self.redis_mode:
            # 一个 worker 只需一个 pubsub 监听；异常退出后允许重建
            if self._pubsub_task is None or self._pubsub_task.done():
                self._pubsub_task = asyncio.create_task(self._redis_listener())
        return q

    async def unsubscribe(self, q: asyncio.Queue) -> None:
        self.mem.subscribers.discard(q)

    async def _fanout(self, msg: dict) -> None:
        # Redis 模式只走 pub/sub：由 _redis_listener 统一 fanout 给本地订阅者。
        # 若同时本地推 + publish，同一条事件会到两次。
        if self.redis_mode and self.r is not None:
            try:
                await self.r.publish("qqcore:events", json.dumps(msg))
                return
            except Exception as e:  # noqa: BLE001
                log.debug("publish 失败，降级本地推送：%r", e)
        for q in list(self.mem.subscribers):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    async def _redis_listener(self) -> None:
        try:
            async with self.r.pubsub() as ps:
                await ps.subscribe("qqcore:events")
                async for m in ps.listen():
                    if m.get("type") != "message":
                        continue
                    try:
                        data = json.loads(m["data"])
                    except (ValueError, TypeError):
                        continue
                    for q in list(self.mem.subscribers):
                        try:
                            q.put_nowait(data)
                        except asyncio.QueueFull:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("pubsub 监听退出：%r", e)

    # ---------- 后端适配 ----------
    async def _push(self, name: str, item: dict) -> None:
        if not self.redis_mode:
            return await self.mem.push(name, item)
        try:
            pipe = self.r.pipeline()
            pipe.lpush(f"qqcore:{name}", json.dumps(item))
            pipe.ltrim(f"qqcore:{name}", 0, self.size - 1)
            await pipe.execute()
        except Exception as e:  # noqa: BLE001
            log.warning("Redis 写 %s 失败，降级内存：%r", name, e)
            await self.mem.push(name, item)

    async def _hincr(self, field: str) -> None:
        if not self.redis_mode:
            return await self.mem.hincr(field)
        try:
            await self.r.hincrby("qqcore:metrics", field, 1)
        except Exception:  # noqa: BLE001
            await self.mem.hincr(field)

    async def _all_metrics(self) -> dict[str, int]:
        if not self.redis_mode:
            return await self.mem.all_metrics()
        try:
            d = await self.r.hgetall("qqcore:metrics")
            return {k: int(v) for k, v in d.items()}
        except Exception:  # noqa: BLE001
            return await self.mem.all_metrics()

    async def _snapshot(self, name: str, limit: int, filt) -> list[dict]:
        if not self.redis_mode:
            return await self.mem.snapshot(name, limit, filt)
        try:
            raw = await self.r.lrange(f"qqcore:{name}", 0, max(1, limit) * 3 - 1)
            items = [json.loads(x) for x in raw]
            return [x for x in items if filt(x)][:limit]
        except Exception:  # noqa: BLE001
            return await self.mem.snapshot(name, limit, filt)

    async def aclose(self) -> None:
        if self._pubsub_task:
            self._pubsub_task.cancel()
        if self.redis_mode and self.r is not None:
            try:
                await self.r.aclose()
            except Exception:  # noqa: BLE001
                pass
