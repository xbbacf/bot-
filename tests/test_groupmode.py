"""群模式选择：存储、身份验证、开关判定。"""
from __future__ import annotations

import os
import tempfile
import unittest

from groupmode import ModeGate, ModeStore


class FakeAPI:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.member_role = "member"
        self.member_fails = False

    async def send_buttons(self, group, text, kb, *, msg_id=None, event_id=None):
        self.calls.append(("buttons", group, text, msg_id, event_id))
        return {"ok": True}

    async def send_group_message(self, group, text=None, *, msg_id=None,
                                 event_id=None, msg_type=0, **kw):
        self.calls.append(("text", text, msg_id, event_id))
        return {"ok": True}

    async def reply_event(self, group, event_id, text):
        self.calls.append(("reply", text))
        return {"ok": True}

    async def get_member_info(self, group, member):
        if self.member_fails:
            raise RuntimeError("11253 内邀能力未开通")
        return {"member_role": self.member_role}


class FakeEv:
    def __init__(self, *, group="g1", user="u1", role="member",
                 button="", msg_id="m1", event_id="e1", content=""):
        self.group_openid = group
        self.user_openid = user
        self.user_role = role
        self.button_data = button
        self.msg_id = msg_id
        self.event_id = event_id
        self.content = content


class ModeTestBase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "mode.db")
        self.store = ModeStore(self.path)
        self.api = FakeAPI()
        self.gate = ModeGate(self.api, self.store)

    async def asyncTearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestModeStore(ModeTestBase):
    async def test_default_is_both(self):
        self.assertTrue(await self.gate.allows("g1", "seaside"))
        self.assertTrue(await self.gate.allows("g1", "admin"))
        self.assertEqual(await self.gate.mode_of("g1"), "both")

    async def test_set_mode_switches_switches(self):
        await self.store.set_mode("g1", "admin", "owner-openid")
        self.assertFalse(await self.gate.allows("g1", "seaside"))
        self.assertTrue(await self.gate.allows("g1", "admin"))
        await self.store.set_mode("g1", "seaside", "owner-openid")
        self.assertTrue(await self.gate.allows("g1", "seaside"))
        self.assertFalse(await self.gate.allows("g1", "admin"))

    async def test_owner_remember_and_expire(self):
        await self.store.remember_owner("g1", "owner-openid")
        self.assertEqual(await self.store.owner_of("g1"), "owner-openid")
        self.assertIsNone(await self.store.owner_of("g1", ttl=-1))


class TestModeButtons(ModeTestBase):
    async def test_non_mode_button_is_ignored(self):
        self.assertFalse(await self.gate.handle_button(FakeEv(button="sea:menu")))

    async def test_stranger_cannot_set(self):
        ev = FakeEv(button="gm:admin", user="stranger")
        self.assertTrue(await self.gate.handle_button(ev))
        self.assertEqual(await self.gate.mode_of("g1"), "both")
        self.assertTrue(any("只有群主" in str(c) for c in self.api.calls))

    async def test_remembered_owner_can_set(self):
        await self.store.remember_owner("g1", "u1")
        self.assertTrue(await self.gate.handle_button(FakeEv(button="gm:admin")))
        self.assertEqual(await self.gate.mode_of("g1"), "admin")
        self.assertTrue(any("已切换" in str(c) for c in self.api.calls))

    async def test_role_lookup_fallback(self):
        self.api.member_role = "owner"
        await self.gate.handle_button(FakeEv(button="gm:seaside", user="u9"))
        self.assertEqual(await self.gate.mode_of("g1"), "seaside")

    async def test_role_lookup_failure_denies(self):
        self.api.member_fails = True
        await self.gate.handle_button(FakeEv(button="gm:both", user="u9"))
        self.assertEqual(await self.gate.mode_of("g1"), "both")
        self.assertTrue(any("只有群主" in str(c) for c in self.api.calls))


class TestModeCommands(ModeTestBase):
    async def test_member_request_denied(self):
        await self.gate.request_card(FakeEv(role="member"))
        self.assertFalse(any(c[0] == "buttons" for c in self.api.calls))

    async def test_owner_request_sends_card_and_remembers(self):
        await self.gate.request_card(FakeEv(role="owner", user="owner-openid"))
        self.assertTrue(any(c[0] == "buttons" for c in self.api.calls))
        self.assertEqual(await self.store.owner_of("g1"), "owner-openid")

    async def test_card_uses_framework_responder_once(self):
        """走框架发送时不能再走一遍兜底，否则同一 msg_id 会发两张卡（seq 撞号）。"""
        calls = []

        async def respond(**kw):
            calls.append(kw)
            return True

        await self.gate.send_card("g1", respond=respond, msg_id="m1")
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0]["markdown"], dict, "markdown 必须是 {content: ...}")
        self.assertTrue(any(b["action"]["type"] == 1
                            for row in calls[0]["keyboard"]["content"]["rows"]
                            for b in row["buttons"]), "回调按钮 action.type 必须是 1")
        self.assertFalse(any(c[0] == "buttons" for c in self.api.calls), "不应再走兜底发送")

    async def test_bot_added_sends_card_once(self):
        self.api.member_role = "member"
        await self.gate.on_bot_added("g1", "op-openid", "ev-1")
        self.assertTrue(await self.store.card_sent("g1"))
        # 再来一次首次交互不应重复发卡
        n = len([c for c in self.api.calls if c[0] == "buttons"])
        await self.gate.maybe_first_card(FakeEv(msg_id="m2"))
        self.assertEqual(len([c for c in self.api.calls if c[0] == "buttons"]), n)


if __name__ == "__main__":
    unittest.main()
