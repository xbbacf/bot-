"""
服务器多 worker / 多容器版的 D5+D6 状态层。

[D5·官档] 消息收发概述 .../server-inter/message/overview.html
          互动事件响应   .../autogen/api/interactions_interaction_id.put.html
[D6·官档] 消息收发概述（频控与被动回复次数）

为什么需要：内存版 Store/Guard 活在单个 Python 进程里。uvicorn --workers 4
或起 4 个容器时，同一事件会被 4 份去重表各自放行，限流也会放大 4 倍，
直接触发平台 40034100。服务器要横向扩展就必须把这层外置。

接口与 session.py / sender.py 完全兼容，可在 App 里平替：
    self.store = RedisStore(url, ttl)
    self.sender.guard = RedisGuard(url, bot_qpm, target_qpm, max_reply)

依赖：pip install redis（或 requirements-server.txt）
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

try:
    import redis.asyncio as aioredis
except ImportError as e:  # pragma: no cover
    raise ImportError(
        "Redis 版需要 redis 包：pip install redis；"
        "单 worker 部署可直接用 qqcore.session.Store / qqcore.sender.Guard"
    ) from e

from .session import Session

# 原子状态转移：读 → 改版本号 → 合并 params → 写回，避免多 worker 并发丢更新
_LUA_TRANSITION = """
local raw = redis.call('GET', KEYS[1])
local s
if raw then
  s = cjson.decode(raw)
else
  s = {screen='root', state='IDLE', version=0, params={}}
end
s.screen = ARGV[1]
s.state  = ARGV[2]
s.version = (s.version or 0) + 1
local extra = cjson.decode(ARGV[3])
for k, v in pairs(extra) do s.params[k] = v end
redis.call('SET', KEYS[1], cjson.encode(s), 'EX', ARGV[4])
return cjson.encode(s)
"""

# 双窗口限流：Bot 维度 + 单关系维度，任一超限则两个 key 都不写入（避免部分计数）
_LUA_ALLOW = """
local now = tonumber(ARGV[1])
local window = 60
for i = 1, 2 do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], 0, now - window)
end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) or
   redis.call('ZCARD', KEYS[2]) >= tonumber(ARGV[3]) then
  return 0
end
local member = ARGV[4]
for i = 1, 2 do
  redis.call('ZADD', KEYS[i], now, member)
  redis.call('PEXPIRE', KEYS[i], 60000)
end
return 1
"""

_LUA_NEXT_SEQ = """
local n = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 3600)
if n > tonumber(ARGV[1]) then return -1 end
return n
"""


class RedisStore:
    def __init__(self, url: str, ttl: int = 300, dedupe_ttl: int = 600,
                 *, client=None, prefix: str = "qqcore") -> None:
        self.ttl = ttl
        self.dedupe_ttl = dedupe_ttl
        self.prefix = prefix
        self.r = client or aioredis.from_url(url, decode_responses=True)

    async def _eval(self, script: str, keys: list[str], args: list) -> object:
        # 直接 EVAL 而非 evalsha：脚本很短，且避免 SCRIPT FLUSH / 副本间
        # script cache 不一致导致的 NOSCRIPT。真实 Redis 与 fakeredis 都支持。
        return await self.r.eval(script, len(keys), *keys, *args)

    def _k(self, key: str) -> str:
        return f"{self.prefix}:sess:{key}"

    async def claim(self, key: str) -> bool:
        # SET NX EX：原子幂等，跨进程生效
        return bool(await self.r.set(
            f"{self.prefix}:seen:{key}", "1", nx=True, ex=self.dedupe_ttl
        ))

    async def get(self, key: str) -> Session:
        raw = await self.r.get(self._k(key))
        if not raw:
            return Session()
        d = json.loads(raw)
        return Session(
            screen=d.get("screen", "root"),
            state=d.get("state", "IDLE"),
            version=d.get("version", 0),
            params=d.get("params", {}),
            expires_at=time.monotonic() + self.ttl,  # TTL 由 Redis 管，这里只为兼容接口
        )

    async def save(self, key: str, s: Session) -> None:
        await self.r.set(self._k(key), json.dumps({
            "screen": s.screen, "state": s.state,
            "version": s.version, "params": s.params,
        }), ex=self.ttl)

    async def transition(self, key: str, *, screen: str, state: str,
                         bump_version: bool = True, **params: Any) -> Session:
        if not bump_version:
            s = await self.get(key)
            s.screen, s.state = screen, state
            s.params.update(params)
            await self.save(key, s)
            return s
        raw = await self._eval(
            _LUA_TRANSITION,
            [self._k(key)],
            [screen, state, json.dumps(params), self.ttl],
        )
        d = json.loads(raw)
        return Session(
            screen=d["screen"], state=d["state"],
            version=d["version"], params=d.get("params", {}),
            expires_at=time.monotonic() + self.ttl,
        )

    async def aclose(self) -> None:
        await self.r.aclose()


class RedisGuard:
    def __init__(self, url: str, bot_qpm: int, target_qpm: int, max_reply: int,
                 *, client=None, prefix: str = "qqcore") -> None:
        self.bot_qpm, self.target_qpm, self.max_reply = bot_qpm, target_qpm, max_reply
        self.prefix = prefix
        self.r = client or aioredis.from_url(url, decode_responses=True)
        self._store = RedisStore(url, client=self.r, prefix=prefix)  # 复用 _eval

    async def allow(self, target: str) -> bool:
        now = str(time.time())
        member = f"{now}-{uuid.uuid4().hex}"      # ZSET member 必须唯一
        ok = await self._store._eval(_LUA_ALLOW, [
            f"{self.prefix}:rl:bot",
            f"{self.prefix}:rl:target:{target}",
        ], [now, self.bot_qpm, self.target_qpm, member])
        return bool(ok)

    async def next_seq(self, anchor: str) -> int | None:
        n = await self._store._eval(_LUA_NEXT_SEQ,
                                    [f"{self.prefix}:seq:{anchor}"],
                                    [self.max_reply])
        return None if int(n) < 0 else int(n)

    async def aclose(self) -> None:
        await self.r.aclose()
