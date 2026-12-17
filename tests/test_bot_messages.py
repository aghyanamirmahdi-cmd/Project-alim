"""Tests for admin-editable button messages."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_high_severity import ADMIN, app, make_context, make_update
import admins as admin_store
import bot_messages as msgs
import menu_settings as ms

EXTRA = 4242
USER = 5


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "CUSTOM_MESSAGES_FILE": os.path.join(self.tmp.name, "custom_messages.json"),
            "ADMINS_FILE": os.path.join(self.tmp.name, "admins.json"), "EXTRA_ADMIN_IDS": ""})
        self.env.start()
        self.old = (ms.SETTINGS_FILE, app.ADMIN_ID)
        ms.SETTINGS_FILE = os.path.join(self.tmp.name, "bot_settings.json")
        app.ADMIN_ID = ADMIN

    def tearDown(self):
        ms.SETTINGS_FILE, app.ADMIN_ID = self.old
        self.env.stop()
        self.tmp.cleanup()

    def callback(self, data, user=ADMIN, context=None):
        update = MagicMock()
        update.callback_query.from_user.id = user
        update.callback_query.data = data
        update.callback_query.answer = AsyncMock()
        update.callback_query.edit_message_text = AsyncMock()
        context = context or make_context()
        asyncio.run(app.callback_handler(update, context))
        return update.callback_query, context

    def text(self, value, user=ADMIN, context=None):
        update = make_update(value, user)
        update.message.forward_origin = None
        context = context or make_context()
        asyncio.run(app.handle_text(update, context))
        return update, context


class StoreTests(Base):
    def test_defaults_are_used_until_overridden(self):
        self.assertEqual(msgs.get("back_home"), "به صفحه اصلی برگشتید.")
        self.assertFalse(msgs.is_custom("back_home"))
        msgs.set_message("back_home", "  سلام دوباره  ")
        self.assertEqual(msgs.get("back_home"), "سلام دوباره")
        self.assertTrue(msgs.is_custom("back_home"))
        self.assertTrue(msgs.reset_message("back_home"))
        self.assertFalse(msgs.reset_message("back_home"))
        self.assertEqual(msgs.get("back_home"), msgs.default("back_home"))

    def test_placeholders_are_plain_substitution(self):
        msgs.set_message("monthly_form", "طرح {plan} با {price} {unknown} { } {0}")
        self.assertEqual(msgs.render("monthly_form", plan="الف", price="1,000"),
                         "طرح الف با 1,000 {unknown} { } {0}")

    def test_invalid_input_rejected(self):
        for bad in ("", "   ", "x" * (msgs.MAX_LENGTH + 1)):
            with self.assertRaises(ValueError):
                msgs.set_message("back_home", bad)
        with self.assertRaises(KeyError):
            msgs.set_message("nope", "x")
        with self.assertRaises(KeyError):
            msgs.reset_message("nope")
        self.assertFalse(msgs.is_custom("back_home"))

    def test_corrupt_or_foreign_data_falls_back_to_defaults(self):
        with open(os.environ["CUSTOM_MESSAGES_FILE"], "w", encoding="utf-8") as handle:
            handle.write("{broken")
        self.assertEqual(msgs.get("back_home"), msgs.default("back_home"))
        with open(os.environ["CUSTOM_MESSAGES_FILE"], "w", encoding="utf-8") as handle:
            handle.write('{"back_home": 5, "unknown": "x", "support_prompt": "پشتیبانی"}')
        self.assertEqual(msgs.get("back_home"), msgs.default("back_home"))
        self.assertEqual(msgs.get("support_prompt"), "پشتیبانی")

    def test_every_message_has_title_and_known_placeholders(self):
        for key, meta in msgs.MESSAGES.items():
            self.assertTrue(meta["title"] and meta["default"], key)
            for name in meta["placeholders"]:
                self.assertIn(name, msgs.PLACEHOLDER_HELP)
                self.assertIn("{" + name + "}", meta["default"], key)
            self.assertLessEqual(len(meta["default"]), msgs.MAX_LENGTH, key)
        # کلیدهای callback باید زیر ۶۴ بایت بمانند
        self.assertTrue(all(len(f"msg_open:{k}") < 64 for k in msgs.MESSAGES))


class IntegrationTests(Base):
    def test_start_uses_custom_welcome(self):
        msgs.set_message("welcome", "خوش آمدی به ربات ما")
        update = make_update("/start", USER)
        asyncio.run(app.start(update, make_context()))
        self.assertEqual(update.message.reply_text.call_args.args[0], "خوش آمدی به ربات ما")

    def test_default_welcome_unchanged(self):
        update = make_update("/start", USER)
        asyncio.run(app.start(update, make_context()))
        self.assertIn("به FormulaOne خوش آمدی", update.message.reply_text.call_args.args[0])

    def test_back_home_and_unavailable_use_custom_text(self):
        msgs.set_message("back_home", "برگشتی خونه")
        update, _ = self.text("بازگشت", user=USER)
        self.assertEqual(update.message.reply_text.call_args.args[0], "برگشتی خونه")
        msgs.set_message("section_unavailable", "فعلاً بسته است")
        self.assertEqual(app.msg("section_unavailable"), "فعلاً بسته است")

    def test_monthly_form_placeholders_filled(self):
        msgs.set_message("monthly_form", "پلن {plan} = {price}")
        self.assertEqual(app.msg("monthly_form", plan="استارت", price=f"{1650000:,}"), "پلن استارت = 1,650,000")


class AdminPanelTests(Base):
    def test_any_admin_can_open_list_and_edit(self):
        admin_store.add_admin(EXTRA)
        update, _ = self.text("تنظیم پیام دکمه‌ها", user=EXTRA)
        self.assertIn("تنظیم پیام", update.message.reply_text.call_args.args[0])
        query, context = self.callback("msg_edit:back_home", user=EXTRA)
        self.assertEqual(context.user_data["awaiting_message_input"], "back_home")
        self.assertEqual(context.bot.send_message.call_args.kwargs["chat_id"], EXTRA)

    def test_non_admin_cannot_use_callbacks(self):
        query, context = self.callback("msg_edit:back_home", user=USER)
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        self.assertNotIn("awaiting_message_input", context.user_data)

    def test_open_shows_current_text_and_placeholders(self):
        query, _ = self.callback("msg_open:monthly_form")
        shown = query.edit_message_text.call_args.args[0]
        self.assertIn("{plan}", shown)
        self.assertIn("{price}", shown)

    def test_unknown_key_is_rejected(self):
        for data in ("msg_open:evil", "msg_edit:evil", "msg_reset:evil", "msg_open"):
            query, context = self.callback(data)
            self.assertTrue(query.answer.call_args.kwargs.get("show_alert"), data)
            self.assertNotIn("awaiting_message_input", context.user_data)

    def test_full_edit_flow_saves_and_applies(self):
        _, context = self.callback("msg_edit:support_prompt")
        update, _ = self.text("با ما تماس بگیرید", context=context)
        self.assertEqual(msgs.get("support_prompt"), "با ما تماس بگیرید")
        self.assertNotIn("awaiting_message_input", context.user_data)
        self.assertEqual(update.message.reply_text.await_count, 2)

    def test_too_long_keeps_waiting_and_saves_nothing(self):
        _, context = self.callback("msg_edit:support_prompt")
        update, _ = self.text("x" * (msgs.MAX_LENGTH + 5), context=context)
        self.assertEqual(context.user_data["awaiting_message_input"], "support_prompt")
        self.assertFalse(msgs.is_custom("support_prompt"))

    def test_back_cancels_without_saving(self):
        _, context = self.callback("msg_edit:support_prompt")
        self.text("بازگشت", context=context)
        self.assertNotIn("awaiting_message_input", context.user_data)
        self.assertFalse(msgs.is_custom("support_prompt"))

    def test_other_admin_button_cancels_input(self):
        _, context = self.callback("msg_edit:support_prompt")
        self.text("مدیریت منو و امکانات", context=context)
        self.assertNotIn("awaiting_message_input", context.user_data)
        self.assertFalse(msgs.is_custom("support_prompt"))

    def test_reset_callback(self):
        msgs.set_message("support_prompt", "x")
        query, _ = self.callback("msg_reset:support_prompt")
        self.assertFalse(msgs.is_custom("support_prompt"))
        query.edit_message_text.assert_awaited()

    def test_list_marks_edited_messages(self):
        msgs.set_message("support_prompt", "x")
        self.assertEqual(msgs.custom_keys(), {"support_prompt"})
        query, _ = self.callback("msg_list")
        query.edit_message_text.assert_awaited()

    def test_session_form_is_plain_text_when_customised(self):
        self.assertFalse(msgs.is_custom("session_form_psychology"))
        msgs.set_message("session_form_psychology", "a < b & c")
        self.assertTrue(msgs.is_custom("session_form_psychology"))

    def test_session_forms_are_separate_messages(self):
        self.assertNotIn("session_form", msgs.MESSAGES)
        msgs.set_message("session_form_psychology", "روانشناسی {plan}")
        self.assertFalse(msgs.is_custom("session_form_analysis"))
        self.assertEqual(msgs.render("session_form_psychology", plan="X"), "روانشناسی X")
        self.assertEqual(msgs.get("session_form_analysis"), msgs.default("session_form_analysis"))

    def test_legacy_session_form_override_is_migrated(self):
        import json
        with open(os.environ["CUSTOM_MESSAGES_FILE"], "w", encoding="utf-8") as fh:
            json.dump({"session_form": "قدیمی", "_extra": {"session_form": [{"id": "a1", "text": "اضافه"}]}}, fh)
        for key in ("session_form_psychology", "session_form_analysis"):
            self.assertEqual(msgs.get(key), "قدیمی")
            self.assertEqual([i["text"] for i in msgs.extras(key)], ["اضافه"])


if __name__ == "__main__":
    unittest.main()
