"""网站控制端离线测试：鉴权、只读门禁、脱敏、写操作、审计、静态页。"""
from __future__ import annotations

import json
import os
import re
import unittest

import httpx
from fastapi.testclient import TestClient

from qqcore.control import event_summary, mask

BASE_ENV = {
    "QQ_APP_ID": "11111111",
    "QQ_APP_SECRET": "DG5g3B4j9X2KOErG",
    "ADMIN_PASSWORD": "pw-123",
    "ADMIN_SECRET": "sign-secret-xyz",
    "ADMIN_COOKIE_SECURE": "false",  # TestClient 用 http，secure cookie 不回传
}

_ORIGINAL_ENV = {k: os.environ.get(k) for k in
                 ("QQ_APP_ID", "QQ_APP_SECRET", "QQ_REDIS_URL",
                  "ADMIN_PASSWORD", "ADMIN_SECRET", "ADMIN_ALLOW_WRITE",
                  "ADMIN_TOKEN", "ADMIN_COOKIE_SECURE")}


def tearDownModule():
    """避免本模块改写的环境变量影响后续测试模块。"""
    for k, v in _ORIGINAL_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def set_env(**overrides):
    for k in ("QQ_REDIS_URL", "ADMIN_ALLOW_WRITE", "ADMIN_TOKEN",
              "ADMIN_PASSWORD", "ADMIN_SECRET", "ADMIN_COOKIE_SECURE"):
        os.environ.pop(k, None)
    for k, v in {**BASE_ENV, **overrides}.items():
        os.environ[k] = str(v)


def build_app(**overrides):
    set_env(**overrides)
    import main
    from qqcore import TokenManager

    ctx = main.App()
    calls: list[tuple[str, str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = {}
        if req.content:
            try:
                body = json.loads(req.content)
            except ValueError:
                pass
        calls.append((req.method, req.url.path, body))
        if req.url.path.endswith("getAppAccessToken"):
            return httpx.Response(200, json={"access_token": "T", "expires_in": "7200"})
        return httpx.Response(200, json={"id": "SENT"})

    ctx.tokens = TokenManager(ctx.s, client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler)))
    # sender 持有旧的 tokens，重建以指向 mock
    from qqcore.sender import Sender
    ctx.sender = Sender(ctx.s, ctx.tokens)
    return ctx, TestClient(ctx.create_app()), calls


class TestMountAndAuth(unittest.TestCase):
    def test_not_mounted_without_credentials(self):
        """安全默认关闭：没配凭证时 /admin 整体 404。"""
        # 空字符串会被 from_env 转成 None
        ctx, client, _ = build_app(ADMIN_PASSWORD="", ADMIN_SECRET="")
        self.assertEqual(client.get("/admin/").status_code, 404)
        self.assertEqual(client.get("/admin/api/overview").status_code, 404)
        # 平台回调不受影响
        self.assertNotEqual(client.post("/qqbot/callback", json={}).status_code, 404)

    def test_login_and_me(self):
        ctx, client, _ = build_app()
        self.assertEqual(client.get("/admin/api/overview").status_code, 401)
        bad = client.post("/admin/api/auth/login", json={"password": "wrong"})
        self.assertEqual(bad.status_code, 401)
        # 手机输入法容易带中文/全角字符，不能因此 500
        cjk = client.post("/admin/api/auth/login", json={"password": "密码"})
        self.assertEqual(cjk.status_code, 401)
        long_cjk = client.post("/admin/api/auth/login", json={"password": "qqbot－全角" * 20})
        self.assertEqual(long_cjk.status_code, 401)
        ok = client.post("/admin/api/auth/login", json={"password": "pw-123"})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["ok"])
        me = client.get("/admin/api/auth/me").json()
        self.assertTrue(me["authenticated"])
        self.assertFalse(me["write_enabled"])
        self.assertEqual(client.get("/admin/api/overview").status_code, 200)
        client.post("/admin/api/auth/logout")
        self.assertEqual(client.get("/admin/api/overview").status_code, 401)

    def test_seaside_stats_endpoint(self):
        """海边数据页只给聚合数字，接口必须 200 且不含任何一句话内容。"""
        ctx, client, _ = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.get("/admin/api/seaside")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data.get("ok"), data)
        for key in ("accounts", "bottles", "bonds", "walls", "echoes_unread"):
            self.assertIn(key, data)
        self.assertIn("floating", data["bottles"])
        self.assertNotIn("content", json.dumps(data))

    def test_static_page(self):
        ctx, client, _ = build_app()
        r = client.get("/admin/")
        self.assertEqual(r.status_code, 200)

        if "/admin/assets/" in r.text:
            # Soybean Admin 构建产物：入口 HTML + hash 路由的打包资源
            self.assertIn("海边", r.text)
            js_path = re.search(r'src="(/admin/assets/[^"]+\.js)"', r.text)
            self.assertIsNotNone(js_path, "入口 HTML 里找不到打包后的 js")
            js = client.get(js_path.group(1))
            self.assertEqual(js.status_code, 200)
            return

        # 兜底：旧的纯静态控制台
        self.assertIn("QQ Bot", r.text)
        css = client.get("/admin/style.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("--bg:", css.text)
        js = client.get("/admin/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("EventSource", js.text)


class TestReadOnly(unittest.TestCase):
    def test_config_is_sanitized(self):
        ctx, client, _ = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        raw = client.get("/admin/api/config").text
        for secret in ("DG5g3B4j9X2KOErG", "sign-secret-xyz", "pw-123",
                       "redis://", "app_secret", "admin_secret"):
            self.assertNotIn(secret, raw, f"配置接口泄露了 {secret}")
        d = client.get("/admin/api/config").json()
        self.assertEqual(d["mode"], "webhook")
        self.assertIn("limits", d)

    def test_mask_and_event_summary(self):
        uid = "A1B2C3D4E5F6A1B2C3D4E5F6A1B2C3D4"
        self.assertNotIn(uid, mask(uid))
        self.assertTrue(mask(uid).endswith(uid[-4:]))
        item = event_summary({
            "id": "EVT", "op": 0, "t": "C2C_MESSAGE_CREATE",
            "d": {"id": "MSG", "content": "x" * 300,
                  "author": {"user_openid": uid}},
        })
        # 列表默认打码；完整 ID 放在 user_full 里，只在管理端点开时展示
        self.assertNotIn(uid, json.dumps(item["user"]))
        self.assertEqual(item["user_full"], uid)
        self.assertNotIn(uid, json.dumps(item["content"]))
        self.assertLessEqual(len(item["content"]), 81)

    def test_monitoring_metrics(self):
        """首页监控：延迟分位、每分钟流量、错误率、功能使用都要有。"""
        ctx, client, _ = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        import asyncio
        asyncio.run(ctx.on_event({
            "id": "EVT-M", "op": 0, "s": 1, "t": "C2C_MESSAGE_CREATE",
            "d": {"id": "MSG-M", "content": "/我的",
                  "author": {"user_openid": "U_MONITOR_VALUE"}},
        }))
        asyncio.run(ctx.control.record_latency(12))
        asyncio.run(ctx.control.record_latency(640))
        ov = client.get("/admin/api/overview").json()
        lat = ov["latency"]
        self.assertGreaterEqual(lat["n"], 2)
        self.assertIsNotNone(lat["p50"])
        self.assertGreaterEqual(lat["p95"], lat["p50"])
        self.assertEqual(len(ov["traffic"]), 30)
        self.assertIn("error_rate", ov)
        f = client.get("/admin/api/features").json()
        self.assertEqual(f["items"][0]["name"], "我的")

    def test_overview_and_screens(self):
        ctx, client, _ = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        ov = client.get("/admin/api/overview").json()
        self.assertIn("totals", ov)
        self.assertFalse(ov["write_enabled"])
        sc = client.get("/admin/api/screens").json()
        self.assertIn("root", sc["screens"])
        self.assertFalse(sc["editable"])


class TestWriteGate(unittest.TestCase):
    def _login(self, **over):
        return build_app(**over)

    MSG = {
        "kind": "c2c", "target": "A1B2C3D4E5F6A1B2C3D4",
        "mode": "active", "text": "hello", "reason": "联调",
    }

    def test_readonly_rejects_write(self):
        ctx, client, calls = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.post("/admin/api/messages", json=self.MSG,
                        headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(calls, [])

    def test_csrf_header_required_for_cookie(self):
        ctx, client, calls = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.post("/admin/api/messages", json=self.MSG)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(calls, [])

    def test_validation(self):
        ctx, client, calls = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        h = {"X-Requested-With": "XMLHttpRequest"}
        cases = [
            ({**self.MSG, "mode": "passive"}, "passive"),
            ({**self.MSG, "target": "../evil/path"}, "非法 OpenID"),
            ({**self.MSG, "reason": ""}, "reason"),
            ({**self.MSG, "text": "x" * 2001}, "长度"),
            ({**self.MSG, "kind": "channel"}, "kind"),
            ({**self.MSG, "mode": "wakeup", "kind": "group"}, "wakeup"),
        ]
        for body, _ in cases:
            with self.subTest(body=body):
                r = client.post("/admin/api/messages", json=body, headers=h)
                self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(calls, [])

    def test_dry_run_does_not_send(self):
        ctx, client, calls = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.post("/admin/api/messages",
                        json={**self.MSG, "dry_run": True},
                        headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["dry_run"])
        self.assertEqual(calls, [], "预演不应产生任何平台请求")
        # 但必须留审计
        audit = client.get("/admin/api/audit").json()["items"]
        self.assertTrue(any(a["action"] == "message.dry_run" for a in audit))

    def test_real_active_send(self):
        ctx, client, calls = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.post("/admin/api/messages", json=self.MSG,
                        headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        posts = [c for c in calls if c[1].startswith("/v2/users/")]
        self.assertEqual(len(posts), 1)
        body = posts[0][2]
        # 主动消息不能带被动回复字段
        self.assertNotIn("event_id", body)
        self.assertNotIn("msg_seq", body)
        self.assertNotIn("is_wakeup", body)
        self.assertEqual(body["content"], "hello")
        # 投递日志 + 审计
        self.assertEqual(len(client.get("/admin/api/deliveries").json()["items"]), 1)
        self.assertTrue(any(a["action"] == "message.send"
                            for a in client.get("/admin/api/audit").json()["items"]))

    def test_bearer_bypasses_csrf(self):
        ctx, client, calls = build_app(ADMIN_ALLOW_WRITE="true", ADMIN_TOKEN="tok-abc")
        r = client.post("/admin/api/messages",
                        json={**self.MSG, "dry_run": True},
                        headers={"Authorization": "Bearer tok-abc"})
        self.assertEqual(r.status_code, 200)


class TestObservability(unittest.TestCase):
    def test_reveal_full_id_only_on_request(self):
        """默认列表打码，只有显式 reveal=1 才带完整 ID。"""
        ctx, client, _ = build_app()
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        import asyncio
        asyncio.run(ctx.on_event({
            "id": "EVT-R", "op": 0, "s": 1, "t": "C2C_MESSAGE_CREATE",
            "d": {"id": "MSG-R", "content": "hi",
                  "author": {"user_openid": "U_REVEAL_FULL_ID"}},
        }))
        plain = json.dumps(client.get("/admin/api/events").json())
        revealed = json.dumps(client.get("/admin/api/events?reveal=1").json())
        self.assertNotIn("U_REVEAL_FULL_ID", plain)
        self.assertIn("U_REVEAL_FULL_ID", revealed)

    def test_event_and_session_flow(self):
        ctx, client, _ = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})

        # 直接灌一个平台事件（走 App.on_event，会落控制面日志）
        import asyncio
        asyncio.run(ctx.on_event({
            "id": "EVT-1", "op": 0, "s": 1, "t": "C2C_MESSAGE_CREATE",
            "d": {"id": "MSG-1", "content": "hi",
                  "author": {"user_openid": "U_OPENID_LONG_VALUE"}},
        }))
        items = client.get("/admin/api/events").json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["type"], "C2C_MESSAGE_CREATE")
        self.assertNotIn("U_OPENID_LONG_VALUE", json.dumps(items))
        self.assertEqual(client.get("/admin/api/overview").json()["totals"]["events"], 1)

        # 会话列表 + 按 ref 清空
        from qqcore.session import Session
        asyncio.run(ctx.store.save("c2c:U_OPENID_LONG_VALUE",
                                   Session(screen="order", state="CHOOSING", version=3)))
        sessions = client.get("/admin/api/sessions").json()["items"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["screen"], "order")
        ref = sessions[0]["ref"]
        r = client.delete("/admin/api/sessions/" + ref,
                          headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(client.get("/admin/api/sessions").json()["items"], [])

    def test_illegal_ref(self):
        ctx, client, _ = build_app(ADMIN_ALLOW_WRITE="true")
        client.post("/admin/api/auth/login", json={"password": "pw-123"})
        r = client.delete("/admin/api/sessions/nothex",
                          headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 400)

    def test_sse_fanout_single_delivery(self):
        """内存模式：一个订阅者只收到一条，不重复推送。"""
        import asyncio
        from qqcore.control import ControlPlane
        from qqcore.config import Settings

        async def go():
            cp = ControlPlane(Settings(app_id="x", app_secret="y"))
            q = await cp.subscribe()
            await cp.record_event({"id": "E1", "op": 0, "t": "C2C_MESSAGE_CREATE",
                                   "d": {"id": "M1", "content": "hi"}})
            first = await asyncio.wait_for(q.get(), timeout=1)
            self.assertEqual(first["kind"], "event")
            try:
                await asyncio.wait_for(q.get(), timeout=0.15)
                self.fail("同一事件被重复推送")
            except asyncio.TimeoutError:
                pass
            await cp.unsubscribe(q)
            await cp.aclose()
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
