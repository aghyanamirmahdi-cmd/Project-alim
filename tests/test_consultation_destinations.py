"""Panel-configurable report groups for single-session and monthly-plan requests."""
import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

def _telegram_missing() -> bool:
    if "telegram" in sys.modules:  # already stubbed by another test module
        return False
    return importlib.util.find_spec("telegram") is None


if _telegram_missing():
    for name in ("telegram", "telegram.ext"):
        sys.modules[name] = MagicMock()

import app
import menu_settings

ADMIN = 999
FORM = "نام و نام خانوادگی: علی رضایی\nشماره تماس: 09121234567\nمقطع: دوازدهم"


def make_update(text, user_id=555):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = "student"
    update.effective_user.full_name = "student"
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def make_context(category, plan_name, price):
    context = MagicMock()
    context.user_data = {
        "bot_session_id": app.BOT_SESSION_ID,
        "waiting_for_consultation_details": True,
        "consultation_registration": {"category": category, "plan_name": plan_name, "price": price},
    }
    context.bot.send_message = AsyncMock()
    return context


class DestinationBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (menu_settings.SETTINGS_FILE, app.DB_FILE, app.ADMIN_ID, app.BACKUP_GROUP_ID,
                    app.LOG_GROUP_ID, app.TARH1_GROUP_ID)
        menu_settings.SETTINGS_FILE = os.path.join(self.tmp.name, "bot_settings.json")
        app.DB_FILE = os.path.join(self.tmp.name, "database.json")
        app.ADMIN_ID, app.BACKUP_GROUP_ID, app.LOG_GROUP_ID, app.TARH1_GROUP_ID = ADMIN, 0, 0, 0

    def tearDown(self):
        (menu_settings.SETTINGS_FILE, app.DB_FILE, app.ADMIN_ID, app.BACKUP_GROUP_ID,
         app.LOG_GROUP_ID, app.TARH1_GROUP_ID) = self.old
        self.tmp.cleanup()

    def submit(self, category, plan_name, price):
        context = make_context(category, plan_name, price)
        asyncio.run(app.handle_text(make_update(FORM), context))
        return [c.kwargs["chat_id"] for c in context.bot.send_message.call_args_list]


class SettingsTests(DestinationBase):
    def test_new_fields_are_registered_and_persist(self):
        for field in ("single_session_group_id", "monthly_plan_group_id"):
            self.assertIn(field, menu_settings.DESTINATION_FIELDS)
            self.assertIn(field, app.DESTINATION_TITLES)
        menu_settings.set_destination("single_session_group_id", "−۱۰۰۱۱۱")
        menu_settings.set_destination("monthly_plan_group_id", "-100222")
        self.assertEqual(menu_settings.destination_override("single_session_group_id"), -100111)
        self.assertEqual(menu_settings.destination_override("monthly_plan_group_id"), -100222)
        menu_settings.set_destination("single_session_group_id", None)
        self.assertIsNone(menu_settings.destination_override("single_session_group_id"))
        self.assertEqual(menu_settings.destination_override("monthly_plan_group_id"), -100222)

    def test_panel_lists_all_four_destinations_together(self):
        keyboard = app.build_backup_keyboard()
        callbacks = [b.callback_data for row in keyboard.inline_keyboard for b in row] \
            if hasattr(keyboard, "inline_keyboard") else []
        if callbacks:
            for field in app.DESTINATION_TITLES:
                self.assertIn(f"bk_set:{field}", callbacks)
                self.assertIn(f"bk_clear:{field}", callbacks)
        text = app.backup_status_text()
        self.assertIn("گروه طرح تک‌جلسه", text)
        self.assertIn("گروه طرح ماهانه", text)


class RoutingTests(DestinationBase):
    def test_single_session_requests_go_to_panel_group(self):
        menu_settings.set_destination("single_session_group_id", -100111)
        menu_settings.set_destination("monthly_plan_group_id", -100222)
        for category in ("psychology_session", "analysis_session"):
            with self.subTest(category=category):
                self.assertEqual(self.submit(category, "plan-" + category, 690_000), [-100111])

    def test_monthly_requests_go_to_their_own_group(self):
        menu_settings.set_destination("single_session_group_id", -100111)
        menu_settings.set_destination("monthly_plan_group_id", -100222)
        self.assertEqual(self.submit("monthly_plan", "استارت", 1_650_000), [-100222])

    def test_fallback_keeps_previous_behaviour_when_unset(self):
        app.TARH1_GROUP_ID, app.LOG_GROUP_ID = -1, -2
        self.assertEqual(app.get_monthly_plan_group_id(), -1)
        self.assertEqual(app.get_single_session_group_id(), -2)
        app.TARH1_GROUP_ID = 0
        self.assertEqual(app.get_monthly_plan_group_id(), -2)
        app.LOG_GROUP_ID = 0
        self.assertEqual(app.get_monthly_plan_group_id(), ADMIN)
        self.assertEqual(app.get_single_session_group_id(), ADMIN)

    def test_panel_value_beats_env_and_clearing_restores_env(self):
        app.TARH1_GROUP_ID, app.LOG_GROUP_ID = -1, -2
        menu_settings.set_destination("monthly_plan_group_id", -100222)
        menu_settings.set_destination("single_session_group_id", -100111)
        self.assertEqual(app.get_monthly_plan_group_id(), -100222)
        self.assertEqual(app.get_single_session_group_id(), -100111)
        menu_settings.set_destination("monthly_plan_group_id", None)
        menu_settings.set_destination("single_session_group_id", None)
        self.assertEqual(app.get_monthly_plan_group_id(), -1)
        self.assertEqual(app.get_single_session_group_id(), -2)


if __name__ == "__main__":
    unittest.main()
