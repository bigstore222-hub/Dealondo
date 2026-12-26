"""tg_inbox 접수함 권한 검사 테스트 — 네트워크 없이 돈다.

실행: cd scraper && python -m unittest test_tg_inbox_auth -v
"""
import os
import unittest
from unittest import mock

os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
os.environ["TELEGRAM_CHAT_ID"] = "111"
os.environ["TELEGRAM_OWNER_ID"] = "222"

import tg_inbox as TI  # noqa: E402

STRANGER = "999"
GROUP = "-100555"


def msg(chat, sender, text="https://example.com/p/1"):
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": int(chat)},
                                        "from": {"id": int(sender)}, "text": text}}


def button(chat, sender, data="post:deadbeef"):
    cq = {"id": "cq1", "from": {"id": int(sender)}, "data": data}
    if chat is not None:
        cq["message"] = {"message_id": 7, "chat": {"id": int(chat)}}
    return {"update_id": 2, "callback_query": cq}


class AuthorizedChatTest(unittest.TestCase):
    def setUp(self):
        # 다른 테스트가 tg_inbox 를 먼저 import 하면 ALLOWED 가 비어 있다 — 여기서 고정한다
        p = mock.patch.object(TI, "ALLOWED", {"111", "222"})
        p.start()
        self.addCleanup(p.stop)
        self.allowed_before = set(TI.ALLOWED)

    def tearDown(self):
        self.assertEqual(TI.ALLOWED, self.allowed_before, "ALLOWED 가 실행 중에 바뀌면 안 된다")

    def test_registered_chat_message(self):
        self.assertEqual(TI.authorized_chat(msg("111", "111")), "111")

    def test_stranger_message_ignored(self):
        self.assertEqual(TI.authorized_chat(msg(STRANGER, STRANGER)), "")

    def test_group_message_ignored(self):
        self.assertEqual(TI.authorized_chat(msg(GROUP, STRANGER)), "")

    def test_owner_message_in_unregistered_group_ignored(self):
        # 메시지는 대화 기준 — 본인이 등록 안 된 그룹에 쓴 글도 처리하지 않는다
        self.assertEqual(TI.authorized_chat(msg(GROUP, "222")), "")

    def test_stranger_button_with_known_draft_ignored(self):
        st = {"drafts": {"deadbeef": {}}}
        u = button(GROUP, STRANGER)
        self.assertTrue(TI._own_button(u, st))      # 초안 id 가 맞아도
        self.assertEqual(TI.authorized_chat(u), "")  # 권한은 생기지 않는다

    def test_owner_button_in_other_chat_answers_privately(self):
        self.assertEqual(TI.authorized_chat(button(GROUP, "222")), "222")

    def test_owner_button_without_message(self):
        self.assertEqual(TI.authorized_chat(button(None, "222")), "222")

    def test_own_button_state_error_is_false(self):
        with mock.patch.object(TI, "load_state", side_effect=OSError("x")):
            self.assertFalse(TI._own_button(button(GROUP, STRANGER)))

    def test_handle_stranger_then_stranger_again_no_side_effects(self):
        st = {"drafts": {"deadbeef": {"msg": 7, "url": "https://example.com", "status": "draft"}},
              "done_updates": []}
        with mock.patch.object(TI, "tg") as tg, mock.patch.object(TI, "tg_safe") as tg_safe:
            TI.handle(st, button(GROUP, STRANGER), dry=True)   # 예전엔 여기서 GROUP 이 허용됐다
            TI.handle(st, msg(GROUP, STRANGER), dry=True)      # → 이 링크가 게시 흐름으로 갔다
        tg.assert_not_called()
        tg_safe.assert_not_called()
        self.assertEqual(st["drafts"]["deadbeef"]["status"], "draft")


if __name__ == "__main__":
    unittest.main()
