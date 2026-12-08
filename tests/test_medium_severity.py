"""Tests for FIX_LIST items 4-6 and 8-10."""
import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

from test_high_severity import Base, app, make_context, make_update
from consultation_plans import MONTHLY_PLANS, SESSION_PLANS, form_error
from env_utils import env_int

USER = 5
FORM = "نام و نام خانوادگی: علی رضایی\nمقطع: دوازدهم\nشماره تماس: ۰۹۱۲ ۱۲۳ ۴۵۶۷"


class EnvAndFormTests(unittest.TestCase):
    def test_env_int(self):
        with patch.dict(os.environ, {"X": ""}):
            self.assertEqual(env_int("X"), 0)
            self.assertEqual(env_int("X", 5000), 5000)
        with patch.dict(os.environ, {"X": " -100 "}):
            self.assertEqual(env_int("X"), -100)

    def test_phone_and_length(self):
        base = "علی رضایی دوازدهم تجربی تهران "
        for phone in ("09121234567", "+98 912 123 4567", "9121234567", "021-12345678", "09121234567 1200"):
            self.assertEqual(form_error(base + phone), "", phone)
        for phone in ("", "12345", "0912123456", "091212345678"):
            self.assertTrue(form_error(base + phone), phone)
        self.assertTrue(form_error("09121234567"))


class FlowTests(Base):
    def send(self, text, context):
        update = make_update(text, USER)
        asyncio.run(app.handle_text(update, context))
        return update

    def test_all_plans_reject_duplicates_until_closed(self):
        buttons = [("monthly_plan", f"{v['name']} — {v['price']:,} تومان") for v in MONTHLY_PLANS.values()]
        buttons += [(key, v["name"]) for key, v in SESSION_PLANS.items()]
        buttons.append(("free_analysis", app.MENU_ITEMS["free_analysis"]["label"]))
        with patch.object(app, "check_member", AsyncMock(return_value=True)), \
                patch.object(app, "is_visible", return_value=True), \
                patch.object(app, "feature_enabled", return_value=True):
            for key, button in buttons:
                with self.subTest(button=button):
                    app.save_db_sync({})
                    context = make_context()
                    self.send(button, context)
                    self.send("کوتاه", context)
                    self.assertEqual(app.load_db()[key], [])
                    self.send(FORM, context)
                    self.assertEqual(len(app.load_db()[key]), 1)
                    again = self.send(button, context)
                    self.assertEqual(again.message.reply_text.call_args.args[0], app.DUPLICATE_MESSAGE)
                    db = app.load_db()
                    db[key][0]["followup_status"] = "completed"
                    app.save_db_sync(db)
                    self.send(button, context)
                    self.send(FORM, context)
                    self.assertEqual(len(app.load_db()[key]), 2)

    def test_monthly_choice_requires_membership(self):
        plan = MONTHLY_PLANS["start"]
        context = make_context()
        with patch.object(app, "check_member", AsyncMock(return_value=False)), \
                patch.object(app, "is_visible", return_value=True):
            self.send(f"{plan['name']} — {plan['price']:,} تومان", context)
        self.assertNotIn("waiting_for_consultation_details", context.user_data)

    def test_hidden_tools_ignore_webapp_data(self):
        for raw in ('{"type":"rank"}', '{"action":"x"}'):
            with patch.object(app, "is_visible", return_value=False), \
                    patch.object(app, "handle_rank_webapp_data", AsyncMock()) as rank, \
                    patch.object(app, "handle_takhmin_webapp_data", AsyncMock()) as taraz:
                update = make_update(user_id=USER)
                update.message.web_app_data.data = raw
                asyncio.run(app.handle_all_webapp_data(update, make_context()))
                rank.assert_not_called()
                taraz.assert_not_called()
