"""تست ادغام آزمون آنلاین با ربات: دکمهٔ منو، باز کردن Mini App، پنل ادمین، پیام نتیجه و بک‌آپ."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_admin_management import ADMIN, USER, Base, app, make_context, make_update  # noqa: F401
import full_backup
import menu_settings as ms
from exam import store as exam_store


class ExamBotTests(Base):
    def setUp(self):
        super().setUp()
        self.db_env = patch.dict(os.environ, {"EXAM_DB_FILE": os.path.join(self.tmp.name, "exam.db"), "EXAM_SEED_SAMPLES": "0"})
        self.db_env.start()
        exam_store.reset_for_tests()
        self.old_base = app.BASE_URL
        app.BASE_URL = "https://f1.example.com"

    def tearDown(self):
        app.BASE_URL = self.old_base
        exam_store.reset_for_tests()
        self.db_env.stop()
        super().tearDown()

    def test_menu_has_exam_button_and_it_can_be_hidden(self):
        labels = [b.text for row in app.get_main_menu_keyboard().keyboard for b in row]
        self.assertIn("آزمون آنلاین 📝", labels)
        ms.set_visibility("online_exam", False)
        labels = [b.text for row in app.get_main_menu_keyboard().keyboard for b in row]
        self.assertNotIn("آزمون آنلاین 📝", labels)

    def test_user_gets_web_app_button(self):
        update = make_update("آزمون آنلاین 📝", USER)
        with patch.object(app, "check_member", AsyncMock(return_value=True)):
            asyncio.run(app.handle_text(update, make_context()))
        markup = update.message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].web_app.url, "https://f1.example.com/exam")

    def test_membership_gate_applies(self):
        update = make_update("آزمون آنلاین 📝", USER)
        with patch.object(app, "check_member", AsyncMock(return_value=False)):
            asyncio.run(app.handle_text(update, make_context()))
        update.message.reply_text.assert_not_awaited()

    def test_admin_panel_button(self):
        self.assertIn(app.EXAM_ADMIN_BUTTON, app.ADMIN_PANEL_BUTTONS)
        update = make_update(app.EXAM_ADMIN_BUTTON, ADMIN)
        asyncio.run(app.handle_text(update, make_context()))
        markup = update.message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].web_app.url, "https://f1.example.com/exam/admin")
        self.assertIn("?link=", markup.inline_keyboard[1][0].url)

    def test_non_admin_cannot_open_panel(self):
        update = make_update(app.EXAM_ADMIN_BUTTON, USER)
        asyncio.run(app.show_exam_admin(update, make_context()))
        self.assertIn("اجازه", update.message.reply_text.await_args.args[0])

    def test_result_notification_goes_through_bot_loop(self):
        fake_bot = MagicMock()
        fake_bot.send_message = AsyncMock()
        loop = asyncio.new_event_loop()
        import threading
        t = threading.Thread(target=loop.run_forever, daemon=True)
        t.start()
        try:
            with patch.object(app, "tg_app", MagicMock(bot=fake_bot)), patch.object(app, "bot_loop", loop):
                app._exam_notify(777, "نتیجه", "abc")
                import time
                for _ in range(50):
                    if fake_bot.send_message.await_count:
                        break
                    time.sleep(0.02)
        finally:
            loop.call_soon_threadsafe(loop.stop)
        kwargs = fake_bot.send_message.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], 777)
        self.assertIn("attempt=abc", kwargs["reply_markup"].inline_keyboard[0][0].web_app.url)

    def test_backup_carries_question_bank(self):
        exam_store.upsert_questions([{"id": "b1", "subject": "شیمی", "text": "?", "options": ["1", "2"], "answer": 1}])
        files = full_backup.collect()
        self.assertEqual(files["exam"]["questions"][0]["id"], "b1")
        exam_store.reset_for_tests()
        with patch.dict(os.environ, {"EXAM_DB_FILE": os.path.join(self.tmp.name, "fresh.db")}):
            full_backup.apply({"exam": files["exam"]}, include_admins=False)
            self.assertEqual(exam_store.stats()["questions"], 1)
            exam_store.reset_for_tests()


if __name__ == "__main__":
    unittest.main()
