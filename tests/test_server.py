"""
服务器运行相关的离线断言：
  - Webhook 验签后立即 ACK，业务在后台跑（不阻塞回调超时）
  - 公网入口关闭 /docs /openapi.json
  - Redis 版 Store/Guard 跨进程幂等、原子版本号、双窗口限流
"""
from __future__ import annotations

import asyncio
import json
import os
import unittest

import httpx
from fastapi import FastAPI

from qqcore import Settings, Signer, make_router

# Redis 版断言用 fakeredis + lupa 模拟；没装就跳过，不阻塞基础测试
try:
    import fakeredis  # noqa: F401
    import lupa  # noqa: F401  fakeredis 执行 EVAL 脚本需要 Lua 运行时
    HAS_FAKEREDIS = True
except ImportError:
    HAS_FAKEREDIS = False

SECRET = "DG5g3B4j9X2KOErG"
TS = "1725442341"
SIG_EXPECT = (
    "87befc99c42c651b3aac0278e71ada338433ae26fcb24307bdc5ad38c1adc2d01bc"
    "fcadc0842edac85e85205028a1132afe09280305f13aa6909ffc2d652c706"
)


def s(**kw) -> Settings:
    return Settings(app_id="11111111", app_secret=SECRET, **kw)


def signed_body() -> tuple[bytes, dict]:
    signer = Signer(SECRET, tolerance=10**9)
    raw = json.dumps({
        "id": "EVT-1", "op": 0, "s": 1, "t": "C2C_MESSAGE_CREATE",
        "d": {"id": "MSG-1", "content": "hi", "author": {"user_openid": "U"}},
    }, separators=(",", ":")).encode()
    sig = signer._sk.sign(TS.encode() + raw).hex()
    return raw, {
        "X-Signature-Ed25519": sig,
        "X-Signature-Timestamp": TS,
        "Content-Type": "application/json",
    }


class TestWebhookAckTiming(unittest.IsolatedAsyncioTestCase):
    async def test_background_ack_precedes_business(self):
        """服务器默认：回 op12 时业务还没跑完，避免平台回调超时重投。"""
        gate = asyncio.Event()
        finished = asyncio.Event()

        async def dispatch(payload):
            await gate.wait()          # 模拟慢业务（大模型 / DB）
            finished.set()

        app = FastAPI()
        app.include_router(make_router(
            s(verify_webhook=True), Signer(SECRET, tolerance=10**9),
            dispatch, background=True,
        ))
        raw, headers = signed_body()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post("/qqbot/callback", content=raw, headers=headers)

        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"op": 12, "d": 0})
        self.assertFalse(finished.is_set(), "业务不应阻塞 ACK")
        gate.set()
        await asyncio.wait_for(finished.wait(), timeout=1)

    async def test_sync_mode_returns_ack1_on_failure(self):
        """本地联调模式：业务抛异常回 d=1 让平台重投。"""
        async def dispatch(payload):
            raise RuntimeError("boom")

        app = FastAPI()
        app.include_router(make_router(
            s(verify_webhook=True), Signer(SECRET, tolerance=10**9),
            dispatch, background=False,
        ))
        raw, headers = signed_body()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post("/qqbot/callback", content=raw, headers=headers)
        self.assertEqual(r.json(), {"op": 12, "d": 1})

    async def test_op13_vector_in_route(self):
        app = FastAPI()
        app.include_router(make_router(
            s(verify_webhook=True), Signer(SECRET, tolerance=10**9),
            lambda p: asyncio.sleep(0), background=True,
        ))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            r = await c.post("/qqbot/callback", json={
                "op": 13, "d": {"plain_token": "Arq0D5A61EgUu4OxUvOp", "event_ts": TS},
            })
        self.assertEqual(r.json()["signature"], SIG_EXPECT)


class TestHardenedASGI(unittest.TestCase):
    def test_docs_disabled_and_healthz_present(self):
        """公网部署不能暴露 /docs /openapi.json。"""
        os.environ.setdefault("QQ_APP_ID", "11111111")
        os.environ.setdefault("QQ_APP_SECRET", SECRET)
        os.environ.pop("QQ_REDIS_URL", None)
        from main import App

        app = App().create_app()
        client = __import__("fastapi.testclient", fromlist=["TestClient"]).TestClient(app)
        self.assertEqual(client.get("/docs").status_code, 404)
        self.assertEqual(client.get("/openapi.json").status_code, 404)
        self.assertEqual(client.get("/healthz").json(), {"ok": True, "redis": False})
        # create_app 挂的回调路由必须真的可用（FastAPI 新版用 _IncludedRouter 包装）
        r = client.post("/qqbot/callback", json={
            "op": 13,
            "d": {"plain_token": "Arq0D5A61EgUu4OxUvOp", "event_ts": TS},
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["signature"], SIG_EXPECT)


@unittest.skipUnless(HAS_FAKEREDIS, "需 pip install fakeredis lupa")
class TestRedisState(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import fakeredis
        from qqcore.redis_store import RedisGuard, RedisStore

        # 两个「进程」共用同一个 FakeServer，模拟多 worker 共享 Redis
        server = fakeredis.FakeServer()
        self.r1 = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        self.r2 = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        self.st1 = RedisStore("redis://unused", 300, client=self.r1)
        self.st2 = RedisStore("redis://unused", 300, client=self.r2)

    async def asyncTearDown(self):
        await self.r1.aclose()

    async def test_claim_is_cross_process(self):
        self.assertTrue(await self.st1.claim("E1"))
        self.assertFalse(await self.st2.claim("E1"))   # 第二个 worker 被挡住

    async def test_transition_is_atomic(self):
        a = await self.st1.transition("c2c:U", screen="order", state="CHOOSING")
        b = await self.st2.transition("c2c:U", screen="root", state="IDLE")
        self.assertEqual(a.version, 1)
        self.assertEqual(b.version, 2)                  # 没丢更新
        self.assertEqual((await self.st1.get("c2c:U")).screen, "root")

    async def test_guard_shared_rate_limit(self):
        from qqcore.redis_store import RedisGuard
        import fakeredis

        r = fakeredis.FakeAsyncRedis(decode_responses=True)
        g1 = RedisGuard("redis://unused", 2, 20, 10, client=r)
        g2 = RedisGuard("redis://unused", 2, 20, 10, client=r)
        self.assertTrue(await g1.allow("U"))
        self.assertTrue(await g2.allow("U"))
        self.assertFalse(await g1.allow("U"))          # 合计 2 次后全局挡住
        await r.aclose()

    async def test_seq_limit(self):
        from qqcore.redis_store import RedisGuard
        import fakeredis

        r = fakeredis.FakeAsyncRedis(decode_responses=True)
        g = RedisGuard("redis://unused", 100, 20, 4, client=r)
        seqs = [await g.next_seq("EVT-1") for _ in range(5)]
        self.assertEqual(seqs[:4], [1, 2, 3, 4])
        self.assertIsNone(seqs[4])
        await r.aclose()


if __name__ == "__main__":
    unittest.main()
