"""点歌权限规则、单人额度、礼物解锁、事件解析与 Cookie 解析单元测试（纯标准库）。"""

from __future__ import annotations

import unittest
from datetime import datetime

from bilibili.cookie_helper import has_login_cookie, parse_cookie_text
from bilibili.danmaku import Danmaku, to_live_event, uid_from_cookie
from core.state import BoardState, SongRuleConfig


class SongRulesTests(unittest.TestCase):
    def test_all_mode_with_per_user_quota_and_admin_exempt(self) -> None:
        state = BoardState()
        state.configure_song_rules(SongRuleConfig(
            permission_mode="all",
            max_songs_per_user=1,
            cooldown_minutes=30,
            admin_exempt=True,
        ))
        ok1, _ = state.process_live_event(Danmaku("观众A", "点歌 晴天", datetime.now(), uid="101"))
        ok2, msg2 = state.process_live_event(Danmaku("观众A", "点歌 稻香", datetime.now(), uid="101"))
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertIn("最多点 1 首", msg2)

        # 房管不受额度限制
        ok3, _ = state.process_live_event(Danmaku("房管", "点歌 晴天", datetime.now(), uid="102", is_admin=True))
        ok4, _ = state.process_live_event(Danmaku("房管", "点歌 稻香", datetime.now(), uid="102", is_admin=True))
        self.assertTrue(ok3)
        self.assertTrue(ok4)

    def test_medal_mode_and_room_check(self) -> None:
        state = BoardState()
        state.configure_song_rules(SongRuleConfig(
            permission_mode="medal",
            min_medal_level=5,
            require_current_room_medal=True,
            max_songs_per_user=0,
        ))
        ok_low, _ = state.process_live_event(
            Danmaku("u1", "点歌 苏州河", datetime.now(), medal_level=4, medal_room_id="21452505"),
            current_room_id="21452505",
        )
        ok_other_room, _ = state.process_live_event(
            Danmaku("u2", "点歌 苏州河", datetime.now(), medal_level=10, medal_room_id="999999"),
            current_room_id="21452505",
        )
        ok_pass, _ = state.process_live_event(
            Danmaku("u3", "点歌 苏州河", datetime.now(), medal_level=5, medal_room_id="21452505"),
            current_room_id="21452505",
        )
        self.assertFalse(ok_low)
        self.assertFalse(ok_other_room)
        self.assertTrue(ok_pass)

    def test_guard_mode(self) -> None:
        state = BoardState()
        state.configure_song_rules(SongRuleConfig(permission_mode="guard", min_guard_level=2))
        self.assertFalse(state.process_live_event(Danmaku("u1", "点歌 晴天", datetime.now(), guard_level=0))[0])
        self.assertFalse(state.process_live_event(Danmaku("u2", "点歌 晴天", datetime.now(), guard_level=3))[0])
        self.assertTrue(state.process_live_event(Danmaku("u3", "点歌 晴天", datetime.now(), guard_level=2))[0])
        self.assertTrue(state.process_live_event(Danmaku("u4", "点歌 稻香", datetime.now(), guard_level=1))[0])

    def test_gift_unlock_accumulates_and_consumes_credit(self) -> None:
        state = BoardState()
        state.configure_song_rules(SongRuleConfig(
            permission_mode="gift",
            min_gift_yuan=5.0,
            max_songs_per_user=0,
        ))
        # 未送礼物不能点
        self.assertFalse(state.process_live_event(Danmaku("老板", "点歌 晴天", datetime.now(), uid="888"))[0])
        # 送 3 元不够
        state.process_live_event(Danmaku("老板", "", datetime.now(), uid="888", event_type="gift", gift_value_yuan=3.0))
        self.assertFalse(state.process_live_event(Danmaku("老板", "点歌 晴天", datetime.now(), uid="888"))[0])
        # 再送 3 元（累计 6 元 >= 5 元，解锁 1 次，余 1 元）
        _, fb = state.process_live_event(Danmaku("老板", "", datetime.now(), uid="888", event_type="gift", gift_value_yuan=3.0))
        self.assertIn("解锁 1 次", fb)
        self.assertTrue(state.process_live_event(Danmaku("老板", "点歌 晴天", datetime.now(), uid="888"))[0])
        # 额度消耗完后再次被拒
        self.assertFalse(state.process_live_event(Danmaku("老板", "点歌 稻香", datetime.now(), uid="888"))[0])

    def test_paused_and_blacklist(self) -> None:
        state = BoardState()
        state.configure_song_rules(SongRuleConfig(blocked_users=("黑粉",)))
        self.assertFalse(state.process_live_event(Danmaku("黑粉", "点歌 晴天", datetime.now()))[0])
        state.configure_song_rules(SongRuleConfig(paused=True))
        self.assertFalse(state.process_live_event(Danmaku("正常观众", "点歌 晴天", datetime.now()))[0])


class LiveEventAndCookieTests(unittest.TestCase):
    def test_to_live_event_parses_danmu_gift_guard_sc(self) -> None:
        danmu = to_live_event({
            "cmd": "DANMU_MSG",
            "info": [[0, 1, 25, 16777215, 1700000000000], "点歌 苏州河", [12345, "测试用户", 1], [12, "橘子", "主播", 21452505], [], [], [], 3],
        })
        self.assertIsNotNone(danmu)
        self.assertEqual(danmu.uid, "12345")
        self.assertEqual(danmu.medal_level, 12)
        self.assertEqual(danmu.medal_room_id, "21452505")
        self.assertEqual(danmu.guard_level, 3)
        self.assertTrue(danmu.is_admin)

        gift = to_live_event({
            "cmd": "SEND_GIFT",
            "data": {"uid": 123, "uname": "送礼人", "giftName": "小花花", "coin_type": "gold", "total_coin": 5000, "timestamp": 1700000000},
        })
        self.assertEqual(gift.event_type, "gift")
        self.assertEqual(gift.gift_value_yuan, 5.0)

        guard = to_live_event({
            "cmd": "GUARD_BUY",
            "data": {"uid": 456, "username": "新舰长", "guard_level": 3, "gift_name": "舰长", "price": 198000, "start_time": 1700000000},
        })
        self.assertEqual(guard.event_type, "guard")
        self.assertEqual(guard.gift_value_yuan, 198.0)

        sc = to_live_event({
            "cmd": "SUPER_CHAT_MESSAGE",
            "data": {"uid": 789, "user_info": {"uname": "SC观众"}, "price": 30, "message": "点歌 稻香", "ts": 1700000000},
        })
        self.assertEqual(sc.event_type, "superchat")
        self.assertEqual(sc.gift_value_yuan, 30.0)
        self.assertEqual(sc.text, "点歌 稻香")

    def test_cookie_parser_supports_netscape_and_raw(self) -> None:
        raw = "SESSDATA=abc123; buvid3=xyz; DedeUserID=98765"
        parsed = parse_cookie_text(raw)
        self.assertTrue(has_login_cookie(parsed))
        self.assertEqual(uid_from_cookie(parsed), 98765)

        netscape = (
            "# Netscape HTTP Cookie File\n"
            ".bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tnet_sess\n"
            ".bilibili.com\tTRUE\t/\tFALSE\t0\tDedeUserID\t424242\n"
            ".google.com\tTRUE\t/\tFALSE\t0\tNID\tignored\n"
        )
        parsed_net = parse_cookie_text(netscape)
        self.assertTrue(has_login_cookie(parsed_net))
        self.assertEqual(uid_from_cookie(parsed_net), 424242)
        self.assertNotIn("NID", parsed_net)


if __name__ == "__main__":
    unittest.main()
