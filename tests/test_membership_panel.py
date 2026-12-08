"""Tests for the admin-configurable membership lock."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_high_severity import ADMIN, app, make_context, make_update
import menu_settings as ms

USER = 5


class PanelBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file = ms.SETTINGS_FILE
        ms.SETTINGS_FILE = os.path.join(self.tmp.name, "bot_settings.json")
        self.patches = patch.multiple(
            app, ADMIN_ID=ADMIN, MAIN_GROUP_ID=-1, MAIN_CHANNEL_ID=-2,
            MAIN_GROUP_URL="https://t.me/envgroup", MAIN_CHANNEL_URL="https://t.me/envchannel")
        self.patches.start()

    def tearDown(self):
        self.patches.stop()
        ms.SETTINGS_FILE = self.old_file
        self.tmp.cleanup()

    def check(self, statuses, user=USER):
        """statuses: chat_id -> status str / Exception. Returns (result, reply mock, asked chat ids)."""
        update = MagicMock()
        update.effective_user.id = user
        update.effective_message.reply_text = AsyncMock()
        context = MagicMock()
        asked = []

        async def get_chat_member(chat_id, user_id):
            asked.append(chat_id)
            value = statuses[chat_id]
            if isinstance(value, Exception):
                raise value
            member = MagicMock()
            member.status = value
            return member

        context.bot.get_chat_member = get_chat_member
        with patch.object(app, "InlineKeyboardButton") as button:
            result = asyncio.run(app.check_member(update, context))
        return result, update.effective_message.reply_text, asked, button

    def callback(self, data, context=None, user=ADMIN):
        update = MagicMock()
        update.callback_query.from_user.id = user
        update.callback_query.data = data
        update.callback_query.answer = AsyncMock()
        update.callback_query.edit_message_text = AsyncMock()
        context = context or make_context()
        asyncio.run(app.callback_handler(update, context))
        return update.callback_query, context


class StorageTests(PanelBase):
    def test_locks_default_on_and_env_is_used(self):
        config = app.membership_config()
        self.assertTrue(config["group"]["locked"] and config["channel"]["locked"])
        self.assertEqual((config["group"]["id"], config["group"]["url"]), (-1, "https://t.me/envgroup"))

    def test_panel_value_overrides_env_and_clear_restores_it(self):
        ms.set_membership_value("group_id", "-1009999")
        ms.set_membership_value("channel_url", "https://t.me/panelchannel")
        config = app.membership_config()
        self.assertEqual(config["group"]["id"], -1009999)
        self.assertEqual(config["channel"]["url"], "https://t.me/panelchannel")
        self.assertEqual(config["channel"]["id"], -2)  # دست‌نخورده
        ms.set_membership_value("group_id", None)
        self.assertEqual(app.membership_config()["group"]["id"], -1)

    def test_validation(self):
        self.assertEqual(ms.normalize_membership_value("group_id", " ‏-۱۰۰۱۲۳ "), -100123)
        for field, bad in (("group_id", "abc"), ("group_id", "0"), ("group_id", "1.5"),
                           ("channel_url", "t.me/x"), ("channel_url", "javascript:alert(1)"),
                           ("channel_url", "https://"), ("nope", "1")):
            with self.assertRaises(ValueError, msg=(field, bad)):
                ms.set_membership_value(field, bad)
        self.assertEqual(ms.load_settings()["membership"], {})  # چیزی ذخیره نشد

    def test_bad_stored_values_are_ignored_and_other_settings_survive(self):
        with open(ms.SETTINGS_FILE, "w", encoding="utf-8") as handle:
            handle.write('{"membership": {"group_id": "oops", "channel_url": "ftp://x", "channel_id": -77},'
                         ' "feature_flags": {"free_analysis_enabled": true}}')
        settings = ms.load_settings()
        self.assertEqual(settings["membership"], {"channel_id": -77})
        ms.set_membership_value("group_url", "https://t.me/g")
        settings = ms.load_settings()
        self.assertTrue(settings["feature_flags"]["free_analysis_enabled"])
        self.assertEqual(settings["membership"]["channel_id"], -77)

    def test_toggle_flags_do_not_touch_membership_values(self):
        ms.set_membership_value("group_id", -5)
        ms.set_feature_flag("membership_group_lock", False)
        self.assertEqual(ms.load_settings()["membership"]["group_id"], -5)
        self.assertFalse(app.membership_config()["group"]["locked"])


class CheckMemberTests(PanelBase):
    def test_both_locks_off_allows_without_api_calls(self):
        ms.set_feature_flag("membership_group_lock", False)
        ms.set_feature_flag("membership_channel_lock", False)
        result, reply, asked, _ = self.check({})
        self.assertTrue(result)
        self.assertEqual(asked, [])
        reply.assert_not_called()

    def test_only_locked_destination_is_checked(self):
        ms.set_feature_flag("membership_group_lock", False)
        result, reply, asked, button = self.check({-2: "left"})
        self.assertFalse(result)
        self.assertEqual(asked, [-2])
        self.assertEqual([c.kwargs["url"] for c in button.call_args_list], ["https://t.me/envchannel"])
        self.assertIn("کانال", reply.call_args.args[0])
        self.assertNotIn("گروه", reply.call_args.args[0])

    def test_unlocked_kind_needs_no_configuration(self):
        ms.set_feature_flag("membership_group_lock", False)
        with patch.multiple(app, MAIN_GROUP_ID=0, MAIN_GROUP_URL=""):
            result, _, _, _ = self.check({-2: "member"})
        self.assertTrue(result)

    def test_locked_kind_without_configuration_blocks_with_notice(self):
        with patch.multiple(app, MAIN_CHANNEL_ID=0, MAIN_CHANNEL_URL=""):
            result, reply, asked, _ = self.check({-1: "member"})
        self.assertFalse(result)
        self.assertEqual(asked, [])
        self.assertIn("پیکربندی", reply.call_args.args[0])

    def test_panel_id_and_url_are_used(self):
        ms.set_membership_value("group_id", -555)
        ms.set_membership_value("group_url", "https://t.me/panelgroup")
        result, _, asked, button = self.check({-555: "left", -2: "member"})
        self.assertFalse(result)
        self.assertEqual(asked, [-555, -2])
        self.assertEqual([c.kwargs["url"] for c in button.call_args_list], ["https://t.me/panelgroup"])

    def test_both_locked_all_members_pass_and_admin_always_passes(self):
        self.assertTrue(self.check({-1: "member", -2: "creator"})[0])
        self.assertTrue(self.check({}, user=ADMIN)[0])

    def test_both_missing_message_and_buttons(self):
        result, reply, _, button = self.check({-1: "left", -2: "kicked"})
        self.assertFalse(result)
        self.assertEqual(button.call_count, 2)
        self.assertIn("کانال و گروه", reply.call_args.args[0])


class AdminFlowTests(PanelBase):
    def test_toggle_callback_flips_lock_and_refreshes_panel(self):
        query, _ = self.callback("member_toggle:group")
        self.assertFalse(app.membership_config()["group"]["locked"])
        self.assertTrue(app.membership_config()["channel"]["locked"])
        query.edit_message_text.assert_awaited()
        self.callback("member_toggle:group")
        self.assertTrue(app.membership_config()["group"]["locked"])

    def test_non_admin_cannot_use_callbacks(self):
        query, _ = self.callback("member_toggle:group", user=USER)
        self.assertTrue(app.membership_config()["group"]["locked"])
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))

    def test_unknown_ids_are_rejected(self):
        for data in ("member_toggle:evil", "member_set:evil", "member_clear:evil"):
            query, context = self.callback(data)
            self.assertTrue(query.answer.call_args.kwargs.get("show_alert"), data)
            self.assertNotIn("awaiting_membership_input", context.user_data)

    def test_set_flow_saves_valid_value(self):
        _, context = self.callback("member_set:channel_id")
        self.assertEqual(context.user_data["awaiting_membership_input"], "channel_id")
        update = make_update("-1002223334445", ADMIN)
        asyncio.run(app.handle_text(update, context))
        self.assertEqual(app.membership_config()["channel"]["id"], -1002223334445)
        self.assertNotIn("awaiting_membership_input", context.user_data)
        self.assertEqual(update.message.reply_text.await_count, 2)

    def test_invalid_input_keeps_waiting_and_saves_nothing(self):
        _, context = self.callback("member_set:group_url")
        update = make_update("not a url", ADMIN)
        asyncio.run(app.handle_text(update, context))
        self.assertEqual(context.user_data["awaiting_membership_input"], "group_url")
        self.assertEqual(ms.load_settings()["membership"], {})
        self.assertIn("نامعتبر", update.message.reply_text.call_args.args[0])

    def test_back_cancels_without_saving(self):
        _, context = self.callback("member_set:group_id")
        update = make_update("بازگشت", ADMIN)
        asyncio.run(app.handle_text(update, context))
        self.assertNotIn("awaiting_membership_input", context.user_data)
        self.assertEqual(ms.load_settings()["membership"], {})

    def test_other_admin_button_cancels_input_and_runs_normally(self):
        _, context = self.callback("member_set:group_id")
        update = make_update("مدیریت منو و امکانات", ADMIN)
        asyncio.run(app.handle_text(update, context))
        self.assertNotIn("awaiting_membership_input", context.user_data)
        self.assertEqual(ms.load_settings()["membership"], {})
        self.assertIn("مدیریت منو", update.message.reply_text.call_args.args[0])

    def test_clear_callback_restores_env(self):
        ms.set_membership_value("group_id", -9)
        self.callback("member_clear:group_id")
        self.assertEqual(app.membership_config()["group"]["id"], -1)

    def test_panel_screen_lists_sources(self):
        ms.set_membership_value("group_id", -9)
        text = app.membership_status_text()
        self.assertIn("-9 (پنل)", text)
        self.assertIn("https://t.me/envgroup (env)", text)

    def test_panel_entry_point_exists_in_menu_management(self):
        with patch.object(app, "InlineKeyboardButton") as button, patch.object(app, "InlineKeyboardMarkup"):
            app.build_menu_management_keyboard()
        self.assertIn("menu_cat:membership", [c.kwargs.get("callback_data") for c in button.call_args_list])


class MembershipUpdateTests(PanelBase):
    def run_update(self, chat_id):
        update = MagicMock()
        update.chat_member.chat.id = chat_id
        update.chat_member.new_chat_member.user.is_bot = False
        update.chat_member.new_chat_member.user.id = USER
        update.chat_member.old_chat_member.status = "left"
        update.chat_member.new_chat_member.status = "member"
        context = MagicMock()
        member = MagicMock()
        member.status = "member"
        context.bot.get_chat_member = AsyncMock(return_value=member)
        context.bot.send_message = AsyncMock()
        asyncio.run(app.on_membership_update(update, context))
        return context

    def test_welcome_sent_for_locked_chat(self):
        self.run_update(-1).bot.send_message.assert_awaited()

    def test_unlocked_chat_is_ignored(self):
        ms.set_feature_flag("membership_group_lock", False)
        context = self.run_update(-1)
        context.bot.send_message.assert_not_called()
        context.bot.get_chat_member.assert_not_called()

    def test_panel_overridden_id_is_recognised(self):
        ms.set_membership_value("group_id", -555)
        self.run_update(-555).bot.send_message.assert_awaited()
        self.run_update(-1).bot.send_message.assert_not_called()


if __name__ == "__main__":
    unittest.main()
