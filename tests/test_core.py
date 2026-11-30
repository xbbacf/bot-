"""
离线自测：不需要真实机器人 / 公网 / 凭证。
    python -m unittest discover -s tests -v

每条断言对应 README 标注索引里的一个「可核对点」。官档改版时先跑这里，
再按标注去查对应文档页。
"""
from __future__ import annotations

import asyncio
import json
import os
import unittest

import httpx

from qqcore import Inbound, Sender, Settings, Signer, Store, TokenManager, normalize
from qqcore.sender import Guard

# 官档「Webhook 方式」给出的完整示例向量
SECRET = "DG5g3B4j9X2KOErG"
EVENT_TS = "1725442341"
PLAIN_TOKEN = "Arq0D5A61EgUu4OxUvOp"
EXPECT_SIG = (
    "87befc99c42c651b3aac0278e71ada338433ae26fcb24307bdc5ad38c1adc2d01bc"
    "fcadc0842edac85e85205028a1132afe09280305f13aa6909ffc2d652c706"
)


def settings(**kw) -> Settings:
    return Settings(app_id="11111111", app_secret=SECRET, **kw)


def payload(t: str, d: dict, *, eid: str = "EVT-1", op: int = 0) -> dict:
    return {"id": eid, "op": op, "s": 42, "t": t, "d": d}


class TestD3Signature(unittest.TestCase):
    def test_official_challenge_vector(self):
        """[D3] 官档示例：seed 算法 + op13 签名必须逐字节一致。"""
        s = Signer(SECRET, tolerance=10**9)
        self.assertEqual(s.sign_challenge(EVENT_TS, PLAIN_TOKEN), EXPECT_SIG)

    def test_verify_roundtrip(self):
        s = Signer(SECRET, tolerance=10**9)
        ts = EVENT_TS
        raw = b'{"op":0,"d":{"content":"hi"}}'
        sig = s._sk.sign(ts.encode() + raw).hex()
        self.assertTrue(s.verify(sig, ts, raw))
        self.assertFalse(s.verify(sig, ts, raw + b"x"))       # body 被篡改
        self.assertFalse(s.verify("00" * 64, ts, raw))         # 错误签名
        self.assertFalse(s.verify("zz", ts, raw))              # 非法 hex

    def test_timestamp_replay_guard(self):
        s = Signer(SECRET, tolerance=300)
        raw = b"{}"
        sig = s._sk.sign(b"1000000000" + raw).hex()
        self.assertFalse(s.verify(sig, "1000000000", raw))     # 过期时间戳


class TestD3WebhookRoute(unittest.TestCase):
    def _client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from qqcore import make_router

        seen: list[dict] = []

        async def dispatch(p):
            seen.append(p)

        app = FastAPI()
        app.include_router(make_router(
            settings(verify_webhook=True), Signer(SECRET, tolerance=10**9), dispatch
        ))
        return TestClient(app), seen

    def test_op13_challenge(self):
        """[D3] 回调地址验证：未签名请求，回包签名必须等于官档示例值。"""
        client, _ = self._client()
        r = client.post("/qqbot/callback", json={
            "op": 13,
            "d": {"plain_token": PLAIN_TOKEN, "event_ts": EVENT_TS},
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["plain_token"], PLAIN_TOKEN)
        self.assertEqual(r.json()["signature"], EXPECT_SIG)

    def test_signed_dispatch_returns_op12_ack(self):
        """[D3] 验签通过 → 派发 → 回 op12；不 ACK 平台会重投。"""
        client, seen = self._client()
        s = Signer(SECRET, tolerance=10**9)
        ts = "1725442341"
        raw = json.dumps(payload("C2C_MESSAGE_CREATE", {
            "id": "MSG-1", "content": "hi", "author": {"user_openid": "U"},
        }), separators=(",", ":")).encode()
        sig = s._sk.sign(ts.encode() + raw).hex()
        r = client.post("/qqbot/callback", content=raw, headers={
            "X-Signature-Ed25519": sig,
            "X-Signature-Timestamp": ts,
            "Content-Type": "application/json",
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"op": 12, "d": 0})
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["d"]["_payload_id"], "EVT-1")

    def test_bad_signature_rejected(self):
        """[D3] 验签失败返回 401 且不派发。"""
        client, seen = self._client()
        r = client.post("/qqbot/callback", content=b'{"op":0}', headers={
            "X-Signature-Ed25519": "00" * 64,
            "X-Signature-Timestamp": "1725442341",
            "Content-Type": "application/json",
        })
        self.assertEqual(r.status_code, 401)
        self.assertEqual(seen, [])


class TestD4Normalize(unittest.TestCase):
    def test_c2c(self):
        ev = normalize(payload("C2C_MESSAGE_CREATE", {
            "id": "MSG-1", "content": "你好",
            "author": {"user_openid": "U-OPENID"},
        }))
        self.assertEqual(ev.kind, "c2c")
        self.assertEqual(ev.event_id, "EVT-1")     # 锚点是最外层 id
        self.assertEqual(ev.msg_id, "MSG-1")
        self.assertEqual(ev.target, "U-OPENID")
        self.assertEqual(ev.content, "你好")

    def test_group(self):
        ev = normalize(payload("GROUP_AT_MESSAGE_CREATE", {
            "id": "MSG-2", "content": " @机器人 /menu", "group_openid": "G-OPENID",
            "author": {"member_openid": "M-OPENID"},
        }))
        self.assertEqual(ev.kind, "group")
        self.assertEqual(ev.target, "G-OPENID")
        self.assertEqual(ev.session_key, "group:G-OPENID:M-OPENID")

    def test_interaction(self):
        ev = normalize(payload("INTERACTION_CREATE", {
            "id": "IT-1", "type": 11, "chat_type": 2,
            "user_openid": "U-OPENID",
            "data": {"resolved": {"button_data": "act:order:list:v3"}},
        }))
        self.assertTrue(ev.needs_ack)
        self.assertEqual(ev.interaction_id, "IT-1")
        self.assertEqual(ev.button_data, "act:order:list:v3")

    def test_notice_and_non_dispatch(self):
        self.assertEqual(normalize(payload("FRIEND_ADD", {})).kind, "notice")
        self.assertIsNone(normalize(payload("READY", {}, op=0) | {"op": 10}))


class TestD5Store(unittest.TestCase):
    def test_claim_and_version(self):
        async def go():
            st = Store(ttl=300)
            self.assertTrue(await st.claim("E1"))
            self.assertFalse(await st.claim("E1"))     # 重复投递被挡
            s = await st.transition("c2c:U", screen="order", state="CHOOSING")
            self.assertEqual(s.version, 1)
            s2 = await st.transition("c2c:U", screen="root", state="IDLE")
            self.assertEqual(s2.version, 2)             # 旧按钮自动失效
        asyncio.run(go())


class TestD6Sender(unittest.TestCase):
    def setUp(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.fail_code = None
        self.unauthorized_once = False

    def client(self) -> httpx.AsyncClient:
        def handler(req: httpx.Request) -> httpx.Response:
            body = {}
            if req.method in ("POST", "PUT") and req.content:
                try:
                    body = json.loads(req.content)
                except ValueError:
                    pass
            self.calls.append((req.method, req.url.path, body))
            if req.url.path.endswith("getAppAccessToken"):
                return httpx.Response(200, json={"access_token": "T", "expires_in": "7200"})
            if req.url.path.startswith("/interactions/"):
                return httpx.Response(200, json={})
            if self.unauthorized_once and req.url.path.startswith("/v2/users/"):
                self.unauthorized_once = False
                return httpx.Response(401, json={"message": "expired"})
            if self.fail_code:
                return httpx.Response(200, json={"code": self.fail_code, "message": "biz fail"})
            return httpx.Response(200, json={"id": "SENT-1"})

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def build(self):
        s = settings()
        tm = TokenManager(s, client=self.client())
        return s, Sender(s, tm), tm

    def test_passive_c2c_payload(self):
        async def go():
            s, sender, tm = self.build()
            ev = Inbound(event_id="EVT-1", type="C2C_MESSAGE_CREATE", kind="c2c",
                         user_openid="U-OPENID", msg_id="MSG-1")
            r = await sender.send(ev, text="hi")
            self.assertTrue(r.ok)
            method, path, body = self.calls[-1]
            self.assertEqual(path, "/v2/users/U-OPENID/messages")
            self.assertEqual(body["msg_id"], "MSG-1")   # 消息事件带 msg_id
            self.assertNotIn("event_id", body)
            self.assertEqual(body["msg_seq"], 1)
            self.assertEqual(body["msg_type"], 0)
            await tm.aclose()
        asyncio.run(go())

    def test_interaction_passive_uses_event_id(self):
        """按钮互动回调用 event_id，不混 msg_id。"""
        async def go():
            s, sender, tm = self.build()
            ev = Inbound(event_id="EVT-9", type="INTERACTION_CREATE",
                         kind="interaction", user_openid="U-OPENID",
                         interaction_id="IT-1", interaction_type=11)
            r = await sender.send(ev, text="hi")
            self.assertTrue(r.ok)
            body = self.calls[-1][2]
            self.assertEqual(body["event_id"], "EVT-9")
            self.assertNotIn("msg_id", body)
            await tm.aclose()
        asyncio.run(go())

    def test_group_interaction_replies_to_group(self):
        """群里的按钮互动（kind=interaction）必须回群，不能回私聊。"""
        async def go():
            s, sender, tm = self.build()
            ev = Inbound(event_id="E", type="INTERACTION_CREATE", kind="interaction",
                         user_openid="U-OPENID", group_openid="G-OPENID",
                         interaction_id="IT-1", interaction_type=11)
            self.assertEqual(ev.target, "G-OPENID")
            r = await sender.send(ev, text="hi")
            self.assertTrue(r.ok)
            self.assertEqual(self.calls[-1][1], "/v2/groups/G-OPENID/messages")
            self.assertEqual(self.calls[-1][2]["event_id"], "E")
            await tm.aclose()
        asyncio.run(go())

    def test_group_endpoint_and_seq_limit(self):
        async def go():
            s, sender, tm = self.build()
            ev = Inbound(event_id="EVT-2", type="GROUP_AT_MESSAGE_CREATE", kind="group",
                         group_openid="G-OPENID", msg_id="MSG-2")
            results = [await sender.send(ev, text=f"m{i}") for i in range(5)]
            self.assertEqual(self.calls[-1][1], "/v2/groups/G-OPENID/messages")
            self.assertTrue(all(r.ok for r in results[:4]))
            self.assertFalse(results[4].ok)          # 4 次被动回复上限
            self.assertIn("次数已用尽", results[4].reason)
            await tm.aclose()
        asyncio.run(go())

    def test_fatal_business_code_not_retried(self):
        async def go():
            s, sender, tm = self.build()
            self.fail_code = 40034128                # 被动窗口/次数超限
            ev = Inbound(event_id="E", type="C2C_MESSAGE_CREATE", kind="c2c",
                         user_openid="U", msg_id="M")
            r = await sender.send(ev, text="hi")
            self.assertFalse(r.ok)
            self.assertFalse(r.retryable)
            await tm.aclose()
        asyncio.run(go())

    def test_401_invalidates_token_and_retries_once(self):
        async def go():
            s, sender, tm = self.build()
            self.unauthorized_once = True
            ev = Inbound(event_id="E", type="C2C_MESSAGE_CREATE", kind="c2c",
                         user_openid="U", msg_id="M")
            r = await sender.send(ev, text="hi")
            self.assertTrue(r.ok)
            posts = [c for c in self.calls if c[1].startswith("/v2/users/")]
            self.assertEqual(len(posts), 2)          # 原请求 + 一次重试
            await tm.aclose()
        asyncio.run(go())

    def test_guard_rate_limit(self):
        async def go():
            g = Guard(bot_qpm=2, target_qpm=20, max_reply=10)
            self.assertTrue(await g.allow("U"))
            self.assertTrue(await g.allow("U"))
            self.assertFalse(await g.allow("U"))     # Bot 维度超限直接丢弃
        asyncio.run(go())


class TestAckPriority(unittest.TestCase):
    def test_ack_before_any_send(self):
        """[D1/D3/D6] 互动回调链路：PUT /interactions 必须排在发消息之前。"""
        os.environ.setdefault("QQ_APP_ID", "11111111")
        os.environ.setdefault("QQ_APP_SECRET", SECRET)
        from main import App

        order: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            order.append(req.url.path)
            if req.url.path.endswith("getAppAccessToken"):
                return httpx.Response(200, json={"access_token": "T", "expires_in": "7200"})
            return httpx.Response(200, json={"id": "SENT"})

        app = App()
        app.tokens = TokenManager(app.s, client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)))
        app.sender = Sender(app.s, app.tokens)

        async def go():
            await app.on_event(payload("INTERACTION_CREATE", {
                "id": "IT-9", "type": 11, "chat_type": 2,
                "user_openid": "U-OPENID",
                "data": {"resolved": {"button_data": "act:menu:v0"}},
            }))
            await app.tokens.aclose()
        asyncio.run(go())

        self.assertEqual(order[0], "/app/getAppAccessToken")
        self.assertEqual(order[1], "/interactions/IT-9")   # ACK 在发消息之前
        self.assertTrue(order[-1].startswith("/v2/users/"))


if __name__ == "__main__":
    unittest.main()
