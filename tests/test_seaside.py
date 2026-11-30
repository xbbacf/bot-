"""海边模块离线测试：身份、限频、漂流瓶、牵绊、按钮、渲染。

不连 QQ、不连 Redis，全部走内存 SQLite + 假 respond。
"""
from __future__ import annotations

import unittest

from qqcore.events import Inbound
from seaside import Seaside
from seaside.services import bond as bond_svc
from seaside.services import bottle as bottle_svc


def msg(text: str, openid: str = "u-A", group: str = "g-1") -> Inbound:
    return Inbound(
        event_id="EV-" + text + openid, type="GROUP_AT_MESSAGE_CREATE",
        kind="group", user_openid=openid, group_openid=group,
        msg_id="MSG-" + text + openid, content=text,
    )


def btn(data: str, openid: str = "u-A", group: str = "g-1") -> Inbound:
    return Inbound(
        event_id="EV-" + data, type="INTERACTION_CREATE", kind="interaction",
        user_openid=openid, group_openid=group, interaction_id="IT-" + data,
        interaction_type=11, button_data=data,
    )


def full_group(text: str, openid: str = "u-A", group: str = "g-1") -> Inbound:
    """群全量消息（群主开了“接收所有消息”但没有 @ 机器人）"""
    return Inbound(
        event_id="EV-full-" + text + openid, type="GROUP_MESSAGE_CREATE",
        kind="group", user_openid=openid, group_openid=group,
        msg_id="MSG-full-" + text + openid, content=text,
    )


def c2c(text: str, openid: str = "u-A") -> Inbound:
    return Inbound(
        event_id="EV-c2c-" + text + openid, type="C2C_MESSAGE_CREATE",
        kind="c2c", user_openid=openid, msg_id="MSG-c2c-" + text + openid,
        content=text,
    )


class Recorder:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, **kw) -> bool:
        self.calls.append(kw)
        return True

    @property
    def texts(self) -> list[str]:
        return [c.get("markdown", {}).get("content") or c.get("text", "") for c in self.calls]


class SeasideTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.sea = Seaside(":memory:")

    async def asyncTearDown(self) -> None:
        await self.sea.close()

    async def ensure(self, ev: Inbound) -> None:
        """测试前置：先把这张平台 ID 注册成名片，再测功能。"""
        from seaside.identity import find_uid, register as register_account
        db = await self.sea.db()
        src = Seaside._source(ev)
        if await find_uid(db, ev.user_openid, src) is None:
            await register_account(db, ev.user_openid, src, "测试" + (ev.user_openid or "")[-2:])

    async def say(self, ev: Inbound) -> Recorder:
        await self.ensure(ev)
        rec = Recorder()
        handled = await self.sea.handle(ev, rec)
        self.assertTrue(handled, "事件未被海边接管")
        return rec

    async def test_identity_is_global_across_groups(self) -> None:
        """名片跟 openid 走，不跟群走：换群不换名片。"""
        db = await self.sea.db()
        from seaside.identity import resolve

        a1 = await resolve(db, "u-A", "group:g-1")
        a2 = await resolve(db, "u-A", "group:g-1")
        other_group = await resolve(db, "u-A", "group:g-2")
        private = await resolve(db, "u-A", "c2c")
        self.assertEqual(a1, a2)
        self.assertEqual(a1, other_group, "同一个 QQ 号在不同群必须是同一张名片")
        self.assertEqual(a1, private, "群聊和私聊也必须是同一张名片")
        self.assertTrue(str(a1).startswith("#"))
        self.assertNotEqual(a1, await resolve(db, "u-B", "group:g-1"))

    async def test_no_second_registration_in_another_group(self) -> None:
        """在 A 群注册过，去 B 群直接就能用，不再弹注册。"""
        await self.say(msg("/我的", openid="u-A", group="g-1"))
        db = await self.sea.db()
        uid = await self._uid(db, "u-A")

        rec = Recorder()
        handled = await self.sea.handle(msg("/我的", openid="u-A", group="g-2"), rec)
        self.assertTrue(handled)
        self.assertIn("海边 · 名片", rec.texts[0], "新群不该再要求注册")
        self.assertNotIn("欢迎来到海边", rec.texts[0])
        self.assertIn(str(uid), rec.texts[0])
        self.assertEqual(await self._uid(db, "u-A"), uid)

        # 两个群都留在 identity 里，但指向同一张名片
        cur = await db.execute("SELECT DISTINCT uid FROM identity WHERE openid=?", ("u-A",))
        self.assertEqual([r[0] for r in await cur.fetchall()], [uid])

    async def test_merge_duplicate_accounts(self) -> None:
        """历史数据：同一个 openid 被拆成两张名片，迁移后合成一张。"""
        from seaside.identity import register as register_account
        from seaside.migrate import merge_duplicate_accounts

        db = await self.sea.db()
        # 模拟旧数据：同名 openid 在两个群各建了一张（先注册的那张更早）
        a = await register_account(db, "u-Z", "group:g-1", "老名片")
        await db.execute("UPDATE account SET created_at=1.0 WHERE uid=?", (a,))
        await db.execute("INSERT INTO account(uid,name,created_at,last_seen) "
                         "VALUES('#OLD2','老名片',?,?)", (2.0, 2.0))
        await db.execute("INSERT OR IGNORE INTO identity(openid,uid,source,last_seen) "
                         "VALUES(?,?,?,?)", ("u-Z", "#OLD2", "group:g-2", 2.0))
        await db.execute("INSERT INTO bottle(id,author,content,created_at) "
                         "VALUES('b1','#OLD2','话说',1.0)")

        report = await merge_duplicate_accounts(db)
        self.assertEqual(len(report), 1)
        cur = await db.execute("SELECT COUNT(*) FROM account WHERE name='老名片'")
        self.assertEqual((await cur.fetchone())[0], 1)
        cur = await db.execute("SELECT author FROM bottle WHERE id='b1'")
        self.assertEqual((await cur.fetchone())[0], a)

    async def test_merge_keeps_user_chosen_name(self) -> None:
        """合并时名片号用最早那张，名字用他自己起的，不能被自动名盖掉。"""
        from seaside.identity import register as register_account
        from seaside.migrate import merge_duplicate_accounts

        db = await self.sea.db()
        a = await register_account(db, "u-Y", "group:g-1", "旅人AAAA")
        await db.execute("UPDATE account SET created_at=1.0 WHERE uid=?", (a,))
        await db.execute("INSERT INTO account(uid,name,created_at,last_seen) "
                         "VALUES('#QING','清舟',?,?)", (2.0, 2.0))
        await db.execute("INSERT OR IGNORE INTO identity(openid,uid,source,last_seen) "
                         "VALUES(?,?,?,?)", ("u-Y", "#QING", "group:g-2", 2.0))

        await merge_duplicate_accounts(db)
        cur = await db.execute("SELECT name FROM account WHERE uid=?", (a,))
        self.assertEqual((await cur.fetchone())[0], "清舟")

    async def test_panel(self) -> None:
        rec = await self.say(msg("/我的"))
        self.assertIn("海边 · 名片", rec.texts[0])
        self.assertIn("#", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        self.assertIsNotNone(kb)
        for row in kb["content"]["rows"]:
            for b in row["buttons"]:
                self.assertLessEqual(len(b["action"]["data"]), 64)
                self.assertEqual(b["action"]["permission"]["type"], 2,
                                 "按钮权限必须是所有人，否则普通用户点击报无权限")

    async def test_unregistered_sees_register_panel(self) -> None:
        rec = Recorder()
        handled = await self.sea.handle(msg("/我的"), rec)
        self.assertTrue(handled)
        self.assertIn("注册", rec.texts[0])
        self.assertNotIn("风评 ·", rec.texts[0])

    async def test_register_flow_creates_fixed_uid(self) -> None:
        rec = Recorder()
        await self.sea.handle(msg("我的"), rec)          # 未注册先给注册面板
        rec = Recorder()
        handled = await self.sea.handle(btn("sea:reg"), rec)
        self.assertTrue(handled)
        self.assertIn("想叫什么", rec.texts[0])

        rec = Recorder()
        await self.sea.handle(msg("清舟"), rec)           # 直接把名字发过来
        self.assertIn("注册好了", rec.texts[0])

        rec = Recorder()
        await self.sea.handle(msg("/我的"), rec)
        self.assertIn("清舟", rec.texts[0])

        db = await self.sea.db()
        uid1 = await self._uid(db, "u-A")
        self.assertTrue(str(uid1).startswith("#"))
        # 再触发一次还是同一张名片
        rec = Recorder()
        await self.sea.handle(msg("/我的", openid="u-A"), rec)
        self.assertEqual(await self._uid(db, "u-A"), uid1)

    async def test_group_reply_mentions_trigger_user(self) -> None:
        """群里回复要先 @ 触发的人，私聊不加。"""
        rec = await self.say(msg("/我的"))
        self.assertTrue(rec.texts[0].startswith('<qqbot-at-user id="u-A" />'))

        rec = await self.say(c2c("/我的"))
        self.assertFalse(rec.texts[0].startswith("<qqbot-at-user"))

    async def test_group_button_pages_mention_trigger_user(self) -> None:
        """点按钮出来的页面（菜单/二级页/结果）也要 @ 触发的人。

        群里按钮走 INTERACTION_CREATE，kind 是 interaction 而不是 group，
        曾经只看 kind 导致菜单页全部漏 @。
        """
        await self.ensure(msg("/我的"))
        for ev in (btn("sea:menu"), btn("sea:nav:bottle"), btn("sea:nav:rel"),
                   btn("sea:nav:set"), btn("sea:settings")):
            rec = Recorder()
            self.assertTrue(await self.sea.handle(ev, rec), ev.button_data)
            self.assertTrue(rec.texts[0].startswith('<qqbot-at-user id="u-A" />'),
                            f"{ev.button_data} 没有 @ 触发者：{rec.texts[0][:40]}")

    async def test_card_is_separate_from_menu(self) -> None:
        """名片页只展示身份，导航在菜单页。"""
        rec = await self.say(msg("/我的"))
        self.assertIn("海边 · 名片", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        buttons = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertEqual(len(buttons), 2)
        self.assertTrue(any(b["action"]["data"] == "sea:menu" for b in buttons))

    async def test_menu_page_has_categories(self) -> None:
        rec = await self.say(msg("/菜单"))
        kb = rec.calls[0]["keyboard"]
        buttons = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        labels = "".join(b["render_data"]["label"] for b in buttons)
        for cat in ("漂流瓶", "关系", "记忆", "群体", "名片"):
            self.assertIn(cat, labels)
        self.assertTrue(any(b["action"]["data"] == "sea:me" for b in buttons))

    async def test_menu_page_is_one_image_only(self) -> None:
        """配了图床后菜单页只有一张图，不再堆分类文案。"""
        from seaside import images
        old = images.STATIC_URL
        try:
            images.STATIC_URL = "https://example.test/static"
            rec = await self.say(msg("/菜单"))
            text = rec.texts[0]
            self.assertEqual(text.count("!["), 1, "菜单页只发一张图")
            self.assertIn("/seaside/main.jpg", text)
            self.assertIn("海边 · 菜单", text, "菜单名要留着")
            self.assertIn("🌙", text, "底部随机文案要留着")
            self.assertNotIn("漂流瓶 ·", text, "六行分类介绍不该再出现")
            self.assertNotIn("━━", text)
            # 没图时必须退回文字菜单，不能发空白消息
            images.STATIC_URL = ""
            rec = await self.say(msg("/菜单"))
            self.assertIn("漂流瓶", rec.texts[0])
        finally:
            images.STATIC_URL = old

    async def test_click_then_type_to_cast(self) -> None:
        """点「投瓶」按钮 → 机器人问一句 → 直接打字就投出去。"""
        rec = await self.say(btn("sea:input:cast"))
        self.assertIn("想说什么", rec.texts[0])
        rec = await self.say(msg("今晚的海很安静"))
        self.assertIn("下海", rec.texts[0])
        db = await self.sea.db()
        cur = await db.execute("SELECT content FROM bottle")
        self.assertEqual((await cur.fetchone())[0], "今晚的海很安静")

    async def test_click_then_type_to_rename(self) -> None:
        await self.say(btn("sea:input:rename"))
        rec = await self.say(msg("清舟"))
        self.assertIn("清舟", rec.texts[0])
        rec = await self.say(msg("/我的"))
        self.assertIn("清舟", rec.texts[0])

    async def test_click_then_type_to_capsule(self) -> None:
        await self.say(btn("sea:input:capsule:7"))
        rec = await self.say(msg("写给七天后的自己"))
        self.assertIn("胶囊", rec.texts[0])
        db = await self.sea.db()
        cur = await db.execute("SELECT content FROM capsule")
        self.assertEqual((await cur.fetchone())[0], "写给七天后的自己")

    async def test_wipe_needs_confirm_button(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(btn("sea:wipe"))
        self.assertIn("不可恢复", rec.texts[0])
        db = await self.sea.db()
        cur = await db.execute("SELECT COUNT(*) FROM account")
        self.assertEqual((await cur.fetchone())[0], 1)
        rec = await self.say(btn("sea:wipe:yes"))
        self.assertIn("清空", rec.texts[0])
        cur = await db.execute("SELECT COUNT(*) FROM account")
        self.assertEqual((await cur.fetchone())[0], 0)

    async def test_slash_command_wins_over_pending(self) -> None:
        await self.say(btn("sea:input:cast"))
        rec = await self.say(msg("/我的"))

    async def test_category_is_second_level(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(btn("sea:nav:bottle"))
        self.assertIn("漂流瓶", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        labels = "".join(b["render_data"]["label"] for b in flat)
        self.assertIn("近海", labels)
        self.assertIn("远海", labels)
        self.assertIn("盲盒", labels)
        self.assertIn("潜深海", labels)
        self.assertIn("返回", labels)

    async def test_social_panel_lists_people(self) -> None:
        await self.say(msg("/我的", openid="u-B"))
        rec = await self.say(msg("/我的"))
        rec = await self.say(btn("sea:social"))
        self.assertIn("往来", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertTrue(any(b["action"]["data"].startswith("sea:act:问候:") for b in flat))

    async def test_social_panel_act_button(self) -> None:
        await self.say(msg("/我的", openid="u-B"))
        db = await self.sea.db()
        uid_b = await self._uid(db, "u-B")
        await self.say(msg("/我的"))
        rec = await self.say(btn(f"sea:act:赠礼:{uid_b}"))
        self.assertIn("心意：3", rec.texts[0])

    async def test_settings_panel_and_toggle(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(btn("sea:settings"))
        self.assertIn("设置", rec.texts[0])
        rec = await self.say(btn("sea:toggle:lowtide"))
        self.assertIn("低潮", rec.texts[0])
        rec = await self.say(msg("/我的"))
        self.assertIn("低潮", rec.texts[0])

    async def test_capsule_panel_and_wall_panel(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(btn("sea:capsule"))
        self.assertIn("时间胶囊", rec.texts[0])
        rec = await self.say(btn("sea:wall"))
        self.assertIn("墙", rec.texts[0])
        rec = await self.say(btn("sea:wallread"))
        self.assertTrue(rec.texts[0].strip())

    async def test_lost_and_bottle_trace(self) -> None:
        rec = await self.say(msg("/失物 我在海边捡到一枚叶子"))
        self.assertIn("失物", rec.texts[0])
        await self.say(msg("/投瓶 一句话"))
        rec = await self.say(msg("/瓶迹"))
        self.assertIn("投出去的瓶", rec.texts[0])

    async def test_acquaintance_records(self) -> None:
        await self.say(msg("/我的"))
        await self.say(msg("/我的", openid="u-B"))
        db = await self.sea.db()
        uid_a = await self._uid(db, "u-A")
        uid_b = await self._uid(db, "u-B")
        bid = await bond_svc.request_bond(db, uid_a, uid_b, "知己")
        await db.execute("UPDATE bond SET status='ended' WHERE bond_id=?", (bid,))
        await db.commit()
        rec = await self.say(msg("/相识记录"))
        self.assertIn("已结束", rec.texts[0])

    async def test_same_time_hint(self) -> None:
        """三个人同一时段出现 → 面板上出现同频提示。"""
        await self.say(msg("/我的", openid="u-A"))
        await self.say(msg("/我的", openid="u-B"))
        await self.say(msg("/我的", openid="u-C"))
        rec = await self.say(msg("/我的"))
        self.assertIn("同频", rec.texts[0])

    async def test_mention_prefix_is_stripped(self) -> None:
        rec = await self.say(msg("<@!1234567> /我的"))
        self.assertIn("海边 · 名片", rec.texts[0])

    async def test_cast_pick_reply_flow(self) -> None:
        await self.say(msg("/投瓶 今晚的海很安静"))
        rec = await self.say(msg("/捞瓶", openid="u-B"))
        self.assertIn("今晚的海很安静", rec.texts[0])

        rec = await self.say(msg("/回 我听见了", openid="u-B"))
        self.assertIn("回音", rec.texts[0])

        rec = await self.say(msg("/看回音", openid="u-A"))
        self.assertIn("我听见了", rec.texts[0])

    async def test_empty_pool(self) -> None:
        rec = await self.say(msg("/捞瓶"))
        self.assertTrue(rec.texts[0].strip(), "空态也要有文案")

    async def test_cast_daily_limit_is_silent(self) -> None:
        await self.say(msg("/投瓶 一"))
        await self.say(msg("/投瓶 二"))
        await self.say(msg("/投瓶 三"))
        rec = await self.say(msg("/投瓶 四"))
        self.assertEqual(rec.calls, [], "第 4 次投瓶应静默失败")

    async def test_long_bottle_is_silent(self) -> None:
        rec = await self.say(msg("/投瓶 " + "字" * 51))
        self.assertEqual(rec.calls, [])

    async def test_bond_full_cycle(self) -> None:
        await self.say(msg("/我的", openid="u-A"))
        await self.say(msg("/我的", openid="u-B"))
        db = await self.sea.db()
        uid_a = await self._uid(db, "u-A")
        uid_b = await self._uid(db, "u-B")

        rec = await self.say(msg(f"/发起绑定 {uid_b}", openid="u-A"))
        self.assertIn("申请", rec.texts[0])

        rec = await self.say(msg("/牵绊", openid="u-B"))
        self.assertIn("等待回应", rec.texts[0])

        bid = (await bond_svc.list_bonds(db, uid_b, ("pending",)))[0][0]
        rec = await self.say(btn(f"sea:bok:{bid[:8]}", openid="u-B"))
        self.assertIn("牵绊已成立", rec.texts[0])

        rec = await self.say(btn(f"sea:bdis:{bid[:8]}", openid="u-A"))
        self.assertIn("7 天", rec.texts[0])

        rec = await self.say(btn(f"sea:bundo:{bid[:8]}", openid="u-A"))
        self.assertIn("撤销", rec.texts[0])

    async def test_dissolve_expires_to_warmth(self) -> None:
        db = await self.sea.db()
        await self.say(msg("/我的", openid="u-A"))
        await self.say(msg("/我的", openid="u-B"))
        uid_a = await self._uid(db, "u-A")
        uid_b = await self._uid(db, "u-B")
        bid = await bond_svc.request_bond(db, uid_a, uid_b, "知己")
        await bond_svc.accept_bond(db, bid, uid_b)
        await bond_svc.dissolve_bond(db, bid, uid_a)
        await db.execute("UPDATE bond SET dissolve_at=0 WHERE bond_id=?", (bid,))
        await db.commit()
        await bond_svc.expire_pending_and_dissolving(db)

        from seaside.services.warmth import count_warmth
        self.assertEqual(await count_warmth(db, uid_a), 1)
        self.assertEqual(await count_warmth(db, uid_b), 1)

    async def test_pending_expiry_makes_no_warmth(self) -> None:
        db = await self.sea.db()
        await self.say(msg("/我的"))
        uid_a = await self._uid(db, "u-A")
        await self.say(msg("/我的", openid="u-B"))
        uid_b = await self._uid(db, "u-B")
        bid = await bond_svc.request_bond(db, uid_a, uid_b, "知己")
        await db.execute("UPDATE bond SET since=1 WHERE bond_id=?", (bid,))
        await db.commit()
        await bond_svc.expire_pending_and_dissolving(db)

        cur = await db.execute("SELECT status FROM bond WHERE bond_id=?", (bid,))
        self.assertEqual((await cur.fetchone())[0], "expired")
        from seaside.services.warmth import count_warmth
        self.assertEqual(await count_warmth(db, uid_a), 0)

    async def test_putback_returns_bottle_to_pool(self) -> None:
        await self.say(msg("/投瓶 放回去的一句话"))
        await self.say(msg("/捞瓶", openid="u-B"))
        rec = await self.say(msg("/放回", openid="u-B"))
        self.assertIn("放回", rec.texts[0])
        db = await self.sea.db()
        cur = await db.execute("SELECT picked FROM bottle")
        self.assertEqual((await cur.fetchone())[0], 0)

    async def test_rumor(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(msg("/风声"))
        self.assertIn("风声", rec.texts[0])

    async def test_unknown_command_not_handled(self) -> None:
        rec = Recorder()
        handled = await self.sea.handle(msg("/不存在的指令"), rec)
        self.assertFalse(handled)
        handled = await self.sea.handle(btn("act:menu:v0"), rec)
        self.assertFalse(handled)

    async def test_full_group_messages_are_counted_silently(self) -> None:
        """全量群消息：不接管、不回复，但要计入海况。"""
        for text in ("大家好", "今天吃啥", "没人说话"):
            rec = Recorder()
            handled = await self.sea.handle(msg(text), rec)
            self.assertFalse(handled, "普通群消息不该被海边接管")
            self.assertEqual(rec.calls, [], "普通群消息不能触发回复")

        rec = await self.say(msg("/海况"))
        self.assertIn("3 句", rec.texts[0])

    async def test_c2c_commands_work(self) -> None:
        await self.ensure(c2c("/我的"))
        rec = Recorder()
        handled = await self.sea.handle(c2c("/我的"), rec)
        self.assertTrue(handled)
        self.assertIn("海边 · 名片", rec.texts[0])

        rec = Recorder()
        handled = await self.sea.handle(c2c("/投瓶 私聊也能投"), rec)
        self.assertTrue(handled)

    async def test_bare_command_after_at(self) -> None:
        """群里 @机器人 后不带斜杠也认（AT 本身就是显式触发）。"""
        await self.ensure(msg("我的"))
        rec = Recorder()
        handled = await self.sea.handle(msg("我的"), rec)
        self.assertTrue(handled)
        self.assertIn("海边 · 名片", rec.texts[0])

    async def test_bare_safe_word_in_full_group(self) -> None:
        """全量群里单独说「我的」「帮助」也认，不要求斜杠。"""
        await self.ensure(full_group("我的"))
        rec = Recorder()
        handled = await self.sea.handle(full_group("我的"), rec)
        self.assertTrue(handled)
        self.assertIn("名片", rec.texts[0])

        rec = Recorder()
        handled = await self.sea.handle(full_group("帮助"), rec)
        self.assertTrue(handled)
        self.assertIn("指令", rec.texts[0])

    async def test_with_args_needs_slash_in_full_group(self) -> None:
        """全量群里「投瓶 …」不带头，避免聊天误触发。"""
        rec = Recorder()
        handled = await self.sea.handle(full_group("投瓶 一句话"), rec)
        self.assertFalse(handled)
        self.assertEqual(rec.calls, [])

    async def test_duplicate_push_ignored(self) -> None:
        """同一句被 AT 事件 + 全量事件推两次时，只处理一次。"""
        ev1 = Inbound(event_id="E1", type="GROUP_AT_MESSAGE_CREATE", kind="group",
                      user_openid="u-A", group_openid="g-1", msg_id="M1", content="/投瓶 只投一次")
        ev2 = Inbound(event_id="E2", type="GROUP_MESSAGE_CREATE", kind="group",
                      user_openid="u-A", group_openid="g-1", msg_id="M2", content="/投瓶 只投一次")
        await self.ensure(ev1)
        rec1, rec2 = Recorder(), Recorder()
        self.assertTrue(await self.sea.handle(ev1, rec1))
        self.assertFalse(await self.sea.handle(ev2, rec2))
        db = await self.sea.db()
        cur = await db.execute("SELECT COUNT(*) FROM bottle")
        self.assertEqual((await cur.fetchone())[0], 1)

    async def test_button_and_text_share_identity_in_c2c(self) -> None:
        """私聊里点按钮和发文字必须是同一张名片（之前的 bug：按钮成了 group:unknown）。"""
        await self.say(c2c("/我的"))
        db = await self.sea.db()
        uid_text = await self._uid(db, "u-A")

        click = Inbound(event_id="I-1", type="INTERACTION_CREATE", kind="interaction",
                        user_openid="u-A", interaction_id="IT-1",
                        interaction_type=11, button_data="sea:me")
        rec = Recorder()
        self.assertTrue(await self.sea.handle(click, rec))

        cur = await db.execute("SELECT uid FROM identity WHERE openid=? ORDER BY source", ("u-A",))
        uids = [r[0] for r in await cur.fetchall()]
        self.assertEqual(len(uids), 1, f"不该出现多张名片: {uids}")
        self.assertEqual(uids[0], uid_text)

    async def test_button_and_text_share_identity_in_group(self) -> None:
        await self.say(msg("/我的"))
        db = await self.sea.db()
        cur = await db.execute("SELECT uid FROM identity WHERE source='group:g-1'")
        uid_text = (await cur.fetchone())[0]

        rec = Recorder()
        self.assertTrue(await self.sea.handle(btn("sea:me"), rec))
        cur = await db.execute("SELECT uid FROM identity WHERE openid=? ORDER BY source", ("u-A",))
        uids = [r[0] for r in await cur.fetchall()]
        self.assertEqual(uids, [uid_text])

    async def test_pick_then_reply_via_button_then_text(self) -> None:
        """复现用户场景：点按钮捞瓶 → 发文字回一句，必须能找到手里的瓶子。"""
        await self.say(msg("/投瓶 今天的天气真好", openid="u-A"))
        await self.say(msg("/我的", openid="u-B"))
        rec = Recorder()
        self.assertTrue(await self.sea.handle(btn("sea:pick", openid="u-B"), rec))
        self.assertIn("捞到一句话", rec.texts[0])

        rec = await self.say(msg("/回 是的", openid="u-B"))
        self.assertIn("回音", rec.texts[0])

    async def test_c2c_chatter_is_silent(self) -> None:
        rec = Recorder()
        handled = await self.sea.handle(c2c("你好呀"), rec)
        self.assertFalse(handled)
        self.assertEqual(rec.calls, [])

    async def test_relation_act_and_affinity(self) -> None:
        await self.say(msg("/我的"))
        db = await self.sea.db()
        uid_b = await self._uid(db, "u-A")
        await self.say(msg("/我的", openid="u-B"))

        rec = await self.say(msg(f"/往来 赠礼 {uid_b}", openid="u-B"))
        self.assertIn("心意：3", rec.texts[0])

        rec = await self.say(msg("/心意", openid="u-B"))
        self.assertIn(uid_b, rec.texts[0])
        self.assertIn("3/100", rec.texts[0])

    async def test_rename_and_bio(self) -> None:
        await self.say(msg("/改名 清舟"))
        rec = await self.say(msg("/简介 会在深夜回话的人"))
        self.assertIn("写好了", rec.texts[0])
        rec = await self.say(msg("/我的"))
        self.assertIn("清舟", rec.texts[0])
        self.assertIn("会在深夜回话的人", rec.texts[0])

    async def test_time_capsule_delivered_on_return(self) -> None:
        rec = await self.say(msg("/时间胶囊 3 写给三个月后的自己"))
        self.assertIn("胶囊", rec.texts[0])
        db = await self.sea.db()
        await db.execute("UPDATE capsule SET due_at=0")
        await db.commit()
        rec = await self.say(msg("/我的"))
        self.assertIn("写给三个月后的自己", rec.texts[0])

    async def test_wall_post_and_read(self) -> None:
        rec = await self.say(msg("/上墙 今晚没人说话"))
        self.assertIn("悄悄话墙", rec.texts[0])
        rec = await self.say(msg("/祝愿 希望明天有风"))
        self.assertIn("祝愿墙", rec.texts[0])
        rec = await self.say(msg("/墙"))
        self.assertIn("今晚没人说话", rec.texts[0])
        self.assertIn("希望明天有风", rec.texts[0])

    async def test_stats_commands(self) -> None:
        for cmd in ("/我的海", "/海图", "/榜单", "/海规"):
            rec = await self.say(msg(cmd))
            self.assertTrue(rec.texts and rec.texts[0], cmd)

    async def test_dissolve_by_text_command(self) -> None:
        db = await self.sea.db()
        await self.say(msg("/我的"))
        await self.say(msg("/我的", openid="u-B"))
        uid_a = await self._uid(db, "u-A")
        uid_b = await self._uid(db, "u-B")
        bid = await bond_svc.request_bond(db, uid_a, uid_b, "知己")
        await bond_svc.accept_bond(db, bid, uid_b)
        rec = await self.say(msg(f"/解除 {uid_b}", openid="u-A"))
        self.assertIn("7 天", rec.texts[0])
        rec = await self.say(msg(f"/撤销 {uid_b}", openid="u-A"))
        self.assertIn("撤销", rec.texts[0])

    async def test_anonymous_and_lowtide_toggle(self) -> None:
        rec = await self.say(msg("/匿名"))
        self.assertIn("匿名", rec.texts[0])
        rec = await self.say(msg("/我的"))
        self.assertIn("全局匿名", rec.texts[0])
        rec = await self.say(msg("/匿名"))
        self.assertIn("海面", rec.texts[0])

        rec = await self.say(msg("/低潮"))
        self.assertIn("低潮", rec.texts[0])

    async def test_warmth_panel_has_rewarm_button(self) -> None:
        db = await self.sea.db()
        await self.say(msg("/我的"))
        await self.say(msg("/我的", openid="u-B"))
        uid_a = await self._uid(db, "u-A")
        uid_b = await self._uid(db, "u-B")
        bid = await bond_svc.request_bond(db, uid_a, uid_b, "知己")
        await bond_svc.accept_bond(db, bid, uid_b)
        await bond_svc.dissolve_bond(db, bid, uid_a)
        await db.execute("UPDATE bond SET dissolve_at=0 WHERE bond_id=?", (bid,))
        await db.commit()
        await bond_svc.expire_pending_and_dissolving(db)

        rec = await self.say(msg("/余温"))
        self.assertIn("余温", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertTrue(any("重燃" in b["render_data"]["label"] for b in flat))

        rec = await self.say(btn(f"sea:rewarm:{uid_b}"))
        self.assertIn("重新燃起", rec.texts[0])
        cur = await db.execute(
            "SELECT status, affinity FROM bond WHERE uid_a IN (?,?) AND uid_b IN (?,?) "
            "AND status='pending'", (uid_a, uid_b, uid_a, uid_b))
        row = await cur.fetchone()
        self.assertEqual(row[0], "pending")
        self.assertEqual(row[1], 30)

    async def test_bind_panel_has_person_buttons(self) -> None:
        await self.say(msg("/我的", openid="u-B"))
        rec = await self.say(msg("/我的"))
        rec = await self.say(btn("sea:bindpanel"))
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertTrue(any(b["action"]["data"].startswith("sea:bindto:知己:") for b in flat))

    async def test_bottle_trace_panel_buttons(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(btn("sea:mybottle"))
        self.assertIn("瓶迹", rec.texts[0])
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertTrue(any(b["action"]["data"] == "sea:pick" for b in flat))

    async def test_cast_result_has_shortcuts(self) -> None:
        rec = await self.say(msg("/投瓶 一句话"))
        kb = rec.calls[0]["keyboard"]
        flat = [b for row in kb["content"]["rows"] for b in row["buttons"]]
        self.assertTrue(any(b["action"]["data"] == "sea:input:cast" for b in flat))

    async def test_echo_resonance(self) -> None:
        await self.say(msg("/我的"))
        db = await self.sea.db()
        uid_b = await self._uid(db, "u-A")
        await self.say(msg("/我的", openid="u-B"))
        await self.say(msg(f"/往来 问候 {uid_b}", openid="u-B"))
        rec = await self.say(msg("/回响"))
        self.assertIn("回响", rec.texts[0])

    async def test_wipe_requires_confirm(self) -> None:
        await self.say(msg("/我的"))
        rec = await self.say(msg("/注销"))
        self.assertIn("确认", rec.texts[0])
        db = await self.sea.db()
        cur = await db.execute("SELECT COUNT(*) FROM account")
        self.assertEqual((await cur.fetchone())[0], 1, "未确认不能删")

        rec = await self.say(msg("/注销 确认"))
        self.assertIn("清空", rec.texts[0])
        cur = await db.execute("SELECT COUNT(*) FROM account")
        self.assertEqual((await cur.fetchone())[0], 0)

    async def test_images_off_by_default(self) -> None:
        """没配图床就一个图都不发，不能因为没图把功能拖坏。"""
        from seaside import images
        self.assertEqual(images.banner("menu"), "")
        self.assertEqual(images.gen_url("x.jpg"), "")

    async def test_banner_markdown(self) -> None:
        """配了图床就按平台语法发图：尺寸写在 alt 里。"""
        from seaside import images
        old = images.STATIC_URL
        try:
            images.STATIC_URL = "https://example.test/static"
            line = images.banner("menu", 900, 225)
            self.assertEqual(
                line,
                "![海边 #900px #225px](https://example.test/static/seaside/main.jpg)\n")
            self.assertEqual(images.banner("not-a-panel"), "")
        finally:
            images.STATIC_URL = old

    async def test_card_render_and_cache(self) -> None:
        """名片卡能画出来，同一份数据复用同一张图（按内容哈希）。"""
        import tempfile
        from pathlib import Path

        from seaside import cards, images as img
        base = Path(img.__file__).resolve().parent.parent / "static" / "seaside" / "card_base.jpg"
        if not (cards._HAS_PIL and base.exists()):
            self.skipTest("没有 Pillow 或底图")
        old_url, old_dir = img.STATIC_URL, img.STATIC_DIR
        with tempfile.TemporaryDirectory() as tmp:
            try:
                root = Path(tmp)
                (root / "seaside").mkdir()
                (root / "seaside" / "card_base.jpg").write_bytes(base.read_bytes())
                img.STATIC_URL, img.STATIC_DIR = "https://example.test/static", root
                data = {"name": "清舟", "uid": "#ABC12", "bio": "会在深夜回话的人",
                        "rep": "默默无闻", "bond": 1, "warm": 0, "res": 2,
                        "status": "正常", "mood": "话会到，只是晚一点"}
                if not cards.available():
                    self.skipTest("本机没有中文字体，跳过名片卡渲染")
                md = cards.markdown(data)
                self.assertIn("https://example.test/static/gen/card-", md)
                first = next((root / "gen").glob("card-*.jpg"))
                self.assertGreater(first.stat().st_size, 2000, "生成的图太小，可能没画上字")
                md2 = cards.markdown(data)
                self.assertEqual(md, md2, "同样的数据应该复用同一张图")
                self.assertEqual(len(list((root / "gen").glob("card-*.jpg"))), 1)
            finally:
                img.STATIC_URL, img.STATIC_DIR = old_url, old_dir

    async def test_space_dimension_and_only_mode(self) -> None:
        """远海要等潮；潜深海只捞深海的；只投/只捞会互相拦住。"""
        await self.say(msg("/投瓶 今晚的海很安静", openid="u-A"))
        rec = await self.say(msg("/远海 这句话投去远海", openid="u-A"))
        self.assertIn("远海", rec.texts[0])

        db = await self.sea.db()
        cur = await db.execute("SELECT space,status FROM bottle WHERE content LIKE '%远海%'")
        space, status = await cur.fetchone()
        self.assertEqual(space, "far")
        self.assertEqual(status, "waiting", "远海要等下一场潮")

        rec = await self.say(msg("/只投", openid="u-A"))
        self.assertIn("只投", rec.texts[0])
        rec = await self.say(msg("/捞瓶", openid="u-A"))
        self.assertNotIn("捞到", rec.texts[0])
        await self.say(msg("/都行", openid="u-A"))

        # 深海：字写满或带情绪词
        rec = await self.say(msg("/投瓶 今天一个人走了很久，有点累，想找个人说说话看", openid="u-B"))
        cur = await db.execute("SELECT depth FROM bottle WHERE author=(SELECT uid FROM identity WHERE openid='u-B' LIMIT 1)")
        self.assertEqual((await cur.fetchone())[0], "deep")

    async def test_easter_egg(self) -> None:
        rec = await self.say(msg("晚安"))
        self.assertIn("晚安", rec.texts[0])

    async def test_capsule_arrives_in_inbox(self) -> None:
        """胶囊到期不推送，下次触发时随回复带出来。"""
        db = await self.sea.db()
        await self.ensure(msg("/我的"))
        from seaside.models import Uid as U
        uid = await self._uid(db, "u-A")
        await db.execute("INSERT INTO capsule(id,uid,content,due_at,delivered) "
                         "VALUES('cap1',?,'未来的话',0,0)", (uid,))
        await db.commit()
        rec = await self.say(msg("/我的"))
        self.assertIn("未来的话", rec.texts[0])

    async def test_lamp_and_cowrite_and_rules(self) -> None:
        """点灯进对方待领；三人合写变风声；三人守则生效。"""
        await self.say(msg("/我的", openid="u-A"))
        await self.say(msg("/我的", openid="u-B"))
        db = await self.sea.db()
        uid_b = await self._uid(db, "u-B")

        rec = await self.say(msg("/点灯 " + uid_b, openid="u-A"))
        self.assertIn("灯", rec.texts[0])
        rec = await self.say(msg("/我的", openid="u-B"))
        self.assertIn("有盏灯", rec.texts[0])

        await self.say(msg("/合写 第一句", openid="u-A"))
        await self.say(msg("/合写 第二句", openid="u-B"))
        rec = await self.say(msg("/合写 第三句", openid="u-C"))
        self.assertIn("风声", rec.texts[0])

        rec = await self.say(msg("/提议 不在深夜催人回话", openid="u-A"))
        self.assertIn("提议", rec.texts[0])
        cur = await db.execute("SELECT id FROM sea_rule ORDER BY id DESC LIMIT 1")
        rid = (await cur.fetchone())[0]
        for who in ("u-A", "u-B", "u-C"):
            rec = await self.say(msg(f"/我守 {rid}", openid=who))
        self.assertIn("生效", rec.texts[0])
        cur = await db.execute("SELECT active FROM sea_rule WHERE id=?", (rid,))
        self.assertEqual((await cur.fetchone())[0], 1)

    @staticmethod
    async def _uid(db, openid: str, source: str | None = None) -> str:
        if source is None:
            cur = await db.execute(
                "SELECT uid FROM identity WHERE openid=? ORDER BY source LIMIT 1", (openid,))
        else:
            cur = await db.execute(
                "SELECT uid FROM identity WHERE openid=? AND source=?", (openid, source))
        return (await cur.fetchone())[0]


if __name__ == "__main__":
    unittest.main()
