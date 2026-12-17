"""Tests for FIX_LIST items 11-18."""
import asyncio
import os
import re
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_high_severity import ADMIN, Base, app, make_context, make_update, store
import menu_settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER = 5
FORM = "نام و نام خانوادگی: علی رضایی\nمقطع: دوازدهم\nشماره تماس: ۰۹۱۲ ۱۲۳ ۴۵۶۷"


def source(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


class FreeAnalysisRecordTests(Base):
    def test_item11_record_has_tracking_fields(self):
        context = make_context()
        with patch.object(app, "check_member", AsyncMock(return_value=True)), \
                patch.object(app, "is_visible", return_value=True), \
                patch.object(app, "feature_enabled", return_value=True):
            for text in (app.MENU_ITEMS["free_analysis"]["label"], FORM):
                asyncio.run(app.handle_text(make_update(text, USER), context))
        rows = app.load_db()["free_analysis"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["registration_id"])
        self.assertTrue(row["created_at"])
        self.assertEqual(row["followup_status"], "new")
        self.assertEqual(row["status"], "new")  # مقدار قدیمی حفظ شده
        self.assertNotIn("price_toman", row)


class AdminKeyboardTests(Base):
    def test_item12_keyboard_restored_for_admin(self):
        sentinel = object()
        with patch.object(app, "get_admin_keyboard", return_value=sentinel):
            # لغو پاسخ
            self.pending()
            update = make_update("لغو پاسخ", ADMIN)
            asyncio.run(app.handle_text(update, make_context()))
            self.assertIs(update.message.reply_text.call_args.kwargs["reply_markup"], sentinel)
            # ارسال موفق پاسخ
            self.pending()
            update = make_update("سلام", ADMIN)
            asyncio.run(app.handle_text(update, make_context()))
            self.assertIs(update.message.reply_text.call_args.kwargs["reply_markup"], sentinel)
            # بازگشت سراسری
            update = make_update("بازگشت", ADMIN)
            asyncio.run(app.handle_text(update, make_context()))
            self.assertIs(update.message.reply_text.call_args.kwargs["reply_markup"], sentinel)

    def test_item12_regular_user_still_gets_user_menu(self):
        user_kb, admin_kb = object(), object()
        with patch.object(app, "get_main_menu_keyboard", return_value=user_kb), \
                patch.object(app, "get_admin_keyboard", return_value=admin_kb):
            update = make_update("بازگشت", USER)
            asyncio.run(app.handle_text(update, make_context()))
            self.assertIs(update.message.reply_text.call_args.kwargs["reply_markup"], user_kb)

    def test_item12_admin_keyboard_lists_all_panel_buttons(self):
        with patch.object(app, "ReplyKeyboardMarkup") as markup:
            app.get_admin_keyboard()
        self.assertEqual(markup.call_args.args[0], [[label] for label in app.ADMIN_PANEL_BUTTONS])


class DeadPathTests(Base):
    def test_item13_dead_registration_path_removed(self):
        code = source("app.py")
        self.assertNotIn("pending_plan", code)
        self.assertNotIn("waiting_for_details", code)

    def test_item13_stale_state_is_inert(self):
        context = make_context()
        context.user_data.update({"waiting_for_details": True, "pending_plan": "طرح ماهانه 🛫"})
        with patch.object(app, "check_member", AsyncMock(return_value=True)):
            asyncio.run(app.handle_text(make_update(FORM, USER), context))
        db = app.load_db()
        self.assertTrue(all(db[key] == [] for key in ("monthly_plan", "single_session", "free_analysis")))


class MembershipErrorTests(unittest.TestCase):
    def run_check(self, statuses):
        """statuses: dict chat_id -> status string or Exception."""
        update = MagicMock()
        update.effective_user.id = USER
        update.effective_message.reply_text = AsyncMock()
        context = MagicMock()

        async def get_chat_member(chat_id, user_id):
            value = statuses[chat_id]
            if isinstance(value, Exception):
                raise value
            member = MagicMock()
            member.status = value
            return member

        context.bot.get_chat_member = get_chat_member
        with patch.multiple(app, ADMIN_ID=ADMIN, MAIN_GROUP_ID=-1, MAIN_CHANNEL_ID=-2,
                            MAIN_GROUP_URL="https://t.me/g", MAIN_CHANNEL_URL="https://t.me/c"), \
                patch.object(app, "InlineKeyboardButton") as button:
            result = asyncio.run(app.check_member(update, context))
        return result, update.effective_message.reply_text, button

    def test_item14_api_error_asks_to_retry_without_join_buttons(self):
        result, reply, button = self.run_check({-1: RuntimeError("boom"), -2: RuntimeError("boom")})
        self.assertFalse(result)
        self.assertNotIn("reply_markup", reply.call_args.kwargs)
        self.assertIn("دوباره تلاش کنید", reply.call_args.args[0])
        button.assert_not_called()

    def test_item14_confirmed_non_member_still_gets_join_prompt(self):
        result, reply, button = self.run_check({-1: "member", -2: "left"})
        self.assertFalse(result)
        self.assertIn("reply_markup", reply.call_args.kwargs)
        self.assertEqual([c.kwargs["url"] for c in button.call_args_list], ["https://t.me/c"])

    def test_item14_member_passes_even_in_mixed_results(self):
        result, _, _ = self.run_check({-1: "member", -2: "administrator"})
        self.assertTrue(result)

    def test_item14_one_member_one_api_error_is_retry_not_join(self):
        result, reply, button = self.run_check({-1: "member", -2: RuntimeError("timeout")})
        self.assertFalse(result)
        self.assertNotIn("reply_markup", reply.call_args.kwargs)
        button.assert_not_called()


class LoggingAndEntrypointTests(unittest.TestCase):
    def test_item15_no_print_calls_in_runtime_modules(self):
        for name in ("app.py", "rank.py", "takhmin_taraz.py", "menu_settings.py",
                     "anonymous_messages.py", "consultation_plans.py", "entekhab_reshteh.py"):
            code = "\n".join(line for line in source(name).splitlines() if not line.lstrip().startswith("#"))
            self.assertIsNone(re.search(r"(?<![\w.])print\(", code), name)

    def test_item15_wsgi_entrypoint_and_single_worker(self):
        # The bot must start inside the worker (post_fork), not at import time in the master.
        self.assertNotIn("init_bot()", source("wsgi.py"))
        self.assertIn("post_fork", source("gunicorn.conf.py"))
        self.assertIn("init_bot", source("gunicorn.conf.py"))
        self.assertIn("gunicorn wsgi:app", source("Procfile"))
        self.assertIn("--workers 1", source("Procfile"))
        self.assertIn("gunicorn", source("requirements.txt"))
        self.assertNotIn("run_flask", source("app.py"))

    def test_item15_init_bot_validates_and_is_idempotent(self):
        old = app.tg_app
        try:
            app.tg_app = None
            with patch.multiple(app, TOKEN="", ADMIN_ID=ADMIN, WEBHOOK_URL="https://x"):
                with self.assertRaises(ValueError):
                    app.init_bot()
            self.assertIsNone(app.tg_app)
            with patch.multiple(app, TOKEN="t", ADMIN_ID=ADMIN, WEBHOOK_URL="https://x"), \
                    patch.object(app, "ApplicationBuilder"), \
                    patch.object(app, "_register_handlers") as register, \
                    patch.object(app.threading, "Thread") as thread:
                app.init_bot()
                app.init_bot()
            register.assert_called_once()
            thread.return_value.start.assert_called_once()
        finally:
            app.tg_app = old


class SettingsBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = menu_settings.SETTINGS_FILE
        menu_settings.SETTINGS_FILE = os.path.join(self.temp.name, "bot_settings.json")

    def tearDown(self):
        menu_settings.SETTINGS_FILE = self.old
        self.temp.cleanup()

    def test_item16_corrupt_file_is_backed_up_before_rewrite(self):
        with open(menu_settings.SETTINGS_FILE, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        menu_settings.set_visibility("support", False)
        with open(menu_settings.SETTINGS_FILE + ".bak", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")
        self.assertFalse(menu_settings.is_visible("support"))  # فایل جدید معتبر است

    def test_item16_second_corruption_does_not_overwrite_first_backup(self):
        for content in ("{first", "{second"):
            with open(menu_settings.SETTINGS_FILE, "w", encoding="utf-8") as handle:
                handle.write(content)
            menu_settings.set_visibility("support", True)
        backups = sorted(f for f in os.listdir(self.temp.name) if f.endswith(".bak"))
        self.assertEqual(len(backups), 2)
        with open(os.path.join(self.temp.name, "bot_settings.json.bak"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{first")

    def test_item16_valid_file_makes_no_backup(self):
        menu_settings.set_visibility("support", False)
        menu_settings.set_visibility("support", True)
        self.assertFalse(any(f.endswith(".bak") for f in os.listdir(self.temp.name)))


class ConsultantsTests(unittest.TestCase):
    def test_item17_no_hardcoded_consultant_list(self):
        self.assertNotIn("مهدیه امیری", source("app.py"))
        self.assertIn("مهدیه امیری", source("consultants.json"))

    def test_item17_missing_file_gives_neutral_message(self):
        with patch.dict(os.environ, {"CONSULTANTS_FILE": "/nonexistent/consultants.json"}):
            text = app.load_consultants_text()
        self.assertIn("در دسترس نیست", text)
        self.assertNotIn("رتبه", text)

    def test_item17_json_file_is_the_source(self):
        with patch.dict(os.environ, {"CONSULTANTS_FILE": os.path.join(ROOT, "consultants.json")}):
            text = app.load_consultants_text()
        self.assertIn("1. مهدیه امیری — رتبه ۲۶", text)


class TestMakerFlagTests(Base):
    def test_item18_flag_and_button_removed(self):
        self.assertNotIn("testmaker", source("app.py"))
        self.assertNotIn("testmaker", source("menu_settings.py"))
        self.assertNotIn("testmaker_purchase_enabled", menu_settings.DEFAULT_SETTINGS["feature_flags"])
        with self.assertRaises(ValueError):
            menu_settings.set_feature_flag("testmaker_purchase_enabled", True)

    def test_item18_old_settings_file_with_flag_still_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = menu_settings.SETTINGS_FILE
            menu_settings.SETTINGS_FILE = os.path.join(tmp, "s.json")
            try:
                with open(menu_settings.SETTINGS_FILE, "w", encoding="utf-8") as handle:
                    handle.write('{"feature_flags": {"free_analysis_enabled": true, "testmaker_purchase_enabled": true}}')
                flags = menu_settings.load_settings()["feature_flags"]
                self.assertTrue(flags["free_analysis_enabled"])
                self.assertNotIn("testmaker_purchase_enabled", flags)
                menu_settings.set_feature_flag("free_analysis_enabled", False)
                self.assertNotIn("testmaker", open(menu_settings.SETTINGS_FILE, encoding="utf-8").read())
            finally:
                menu_settings.SETTINGS_FILE = old


if __name__ == "__main__":
    unittest.main()


class TelegramFilterNamesTests(unittest.TestCase):
    """The suite stubs `telegram`, so wrong filter names would otherwise only fail at deploy time."""

    VALID = {"ANIMATION", "AUDIO", "COMMAND", "ChatType.PRIVATE", "Document.ALL", "PHOTO",
             "StatusUpdate.WEB_APP_DATA", "Sticker.ALL", "ChatType.GROUPS", "REPLY", "MessageFilter", "TEXT", "User", "VIDEO", "VOICE",
             "VIDEO_NOTE", "LOCATION", "CONTACT", "POLL", "UpdateType.MESSAGE"}

    def test_only_known_ptb_21_filter_names_are_used(self):
        used = set(re.findall(r"filters\.([A-Za-z_]+(?:\.[A-Z_]+)?)", source("app.py")))
        self.assertEqual(used - self.VALID, set())


class TokenLeakTests(unittest.TestCase):
    def test_httpx_request_logs_are_suppressed(self):
        import logging
        # آدرس درخواست‌های httpx شامل BOT_TOKEN است و نباید در لاگ بیاید.
        self.assertGreaterEqual(logging.getLogger("httpx").getEffectiveLevel(), logging.WARNING)
