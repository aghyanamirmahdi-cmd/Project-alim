"""Tests for any number of extra messages per button."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from test_bot_messages import Base, USER, EXTRA
from test_high_severity import app, make_update, make_context
import bot_messages as msgs


def sent(update):
    return [c.args[0] for c in update.message.reply_text.call_args_list]


class StoreTests(Base):
    def test_add_edit_move_delete(self):
        a, b = msgs.add_extra("welcome", "یک"), msgs.add_extra("welcome", "دو")
        self.assertTrue(msgs.move_extra("welcome", b, -1))
        self.assertFalse(msgs.move_extra("welcome", b, -1))
        self.assertTrue(msgs.set_extra("welcome", a, "یک جدید"))
        self.assertEqual(msgs.render_all("welcome")[1:], ["دو", "یک جدید"])
        self.assertTrue(msgs.delete_extra("welcome", b))
        self.assertFalse(msgs.delete_extra("welcome", b))
        self.assertEqual(msgs.render_all("welcome")[1:], ["یک جدید"])

    def test_main_text_changes_keep_extras(self):
        msgs.add_extra("support_prompt", "اضافه")
        msgs.set_message("support_prompt", "اصلی")
        self.assertEqual(msgs.render_all("support_prompt"), ["اصلی", "اضافه"])
        msgs.reset_message("support_prompt")
        self.assertEqual(msgs.render_all("support_prompt"), [msgs.default("support_prompt"), "اضافه"])

    def test_no_count_limit_and_placeholders(self):
        for n in range(150):
            msgs.add_extra("monthly_form", f"{n} {{plan}}")
        self.assertEqual(msgs.render_all("monthly_form", plan="الف", price="1")[150], "149 الف")
        for page in (0, 9, 18, 99):
            text, _ = app.build_message_view("monthly_form", page)
            self.assertLess(len(text), 4096)


class SendTests(Base):
    def test_all_sent_in_order_keyboard_on_last(self):
        msgs.add_extra("welcome", "دوم")
        msgs.add_extra("welcome", "سوم")
        update = make_update("/start", USER)
        asyncio.run(app.start(update, make_context()))
        self.assertEqual(sent(update), [msgs.default("welcome"), "دوم", "سوم"])
        calls = update.message.reply_text.call_args_list
        self.assertEqual([("reply_markup" in c.kwargs) for c in calls], [False, False, True])

    def test_html_only_for_default_main_text(self):
        msgs.add_extra("session_form_psychology", "a < b")
        update = make_update()
        asyncio.run(app.send_msg(update, "session_form_psychology", parse_mode="HTML", values={"plan": "p", "price": "1"}))
        self.assertEqual([c.kwargs.get("parse_mode") for c in update.message.reply_text.call_args_list],
                         ["HTML", None])

    def test_flood_limit_is_retried_and_failure_does_not_stop_rest(self):
        msgs.add_extra("back_home", "دوم")
        msgs.add_extra("back_home", "سوم")
        flood = Exception("flood")
        flood.retry_after = 1
        update = make_update()
        update.message.reply_text = AsyncMock(side_effect=[flood, None, Exception("x"), None])
        with patch("asyncio.sleep", new=AsyncMock()) as sleep:
            asyncio.run(app.send_msg(update, "back_home"))
        sleep.assert_awaited_once_with(1)
        self.assertEqual(sent(update)[-1], "سوم")


class PanelTests(Base):
    def test_add_many_then_done(self):
        _, context = self.callback("msg_xadd:support_prompt")
        for value in ("یک", "دو", "سه"):
            self.text(value, context=context)
        self.assertIn("awaiting_message_input", context.user_data)
        self.text(app.MESSAGES_DONE_BUTTON, context=context)
        self.assertNotIn("awaiting_message_input", context.user_data)
        self.assertEqual([i["text"] for i in msgs.extras("support_prompt")], ["یک", "دو", "سه"])

    def test_panel_button_ends_adding_without_saving_it(self):
        _, context = self.callback("msg_xadd:support_prompt")
        self.text("مدیریت منو و امکانات", context=context)
        self.assertEqual(msgs.extras("support_prompt"), [])
        self.assertNotIn("awaiting_message_input", context.user_data)

    def test_edit_delete_confirm_and_stale(self):
        item = msgs.add_extra("support_prompt", "قدیم")
        _, context = self.callback(f"msg_xedit:support_prompt:{item}")
        self.text("جدید", context=context)
        self.assertEqual(msgs.extras("support_prompt")[0]["text"], "جدید")
        self.callback(f"msg_xdel:support_prompt:{item}")
        self.assertEqual(len(msgs.extras("support_prompt")), 1)
        self.callback(f"msg_xdelok:support_prompt:{item}")
        self.assertEqual(msgs.extras("support_prompt"), [])
        query, _ = self.callback(f"msg_xopen:support_prompt:{item}")
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))

    def test_non_admin_cannot_add(self):
        _, context = self.callback("msg_xadd:welcome", user=USER)
        self.assertNotIn("awaiting_message_input", context.user_data)


if __name__ == "__main__":
    unittest.main()
