"""آزمون‌های رگرسیون برای اصلاحات بازبینی ۱۴ دسامبر ۲۰۲۶."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import test_high_severity as base
from test_high_severity import app, make_update, make_context, ADMIN, store
import admins as admin_store
import broadcast


class StableReferenceTests(unittest.TestCase):
    def test_stale_button_does_not_hit_another_student(self):
        rows = [{"name": "علی", "registration_id": "aaaa1111"},
                {"name": "سارا", "registration_id": "bbbb2222"},
                {"name": "رضا", "registration_id": "cccc3333"}]
        ref = app.record_ref(1, rows[1])  # دکمهٔ «سارا»
        rows.pop(0)  # علی حذف شد؛ سارا حالا اندیس ۰ است
        index, tag = app.parse_ref(ref)
        self.assertEqual(rows[app.resolve_record(rows, index, tag)]["name"], "سارا")
        rows.pop(0)  # سارا هم حذف شد
        self.assertIsNone(app.resolve_record(rows, index, tag))

    def test_legacy_rows_and_untagged_buttons(self):
        rows = [{"name": "قدیمی", "details": "x"}]
        tag = app.record_tag(rows[0])
        rows[0]["followup_status"] = "in_progress"  # تغییر وضعیت برچسب را عوض نمی‌کند
        self.assertEqual(app.resolve_record(rows, 0, tag), 0)
        self.assertIsNone(app.resolve_record(rows, 0, None))  # دکمهٔ قدیمی بدون برچسب

    def test_callback_data_fits_telegram_limit(self):
        row = {"registration_id": "f" * 32}
        data = f"regstatus_psychology_session_{app.record_ref(9999, row)}_progress"
        self.assertLessEqual(len(data.encode()), 64)


class AdminInputIsolationTests(base.Base):
    def test_backup_input_is_not_sent_as_anonymous_reply(self):
        self.pending()
        context = make_context()
        asyncio.run(app.begin_admin_input(context, ADMIN, "awaiting_admin_input"))
        self.assertIsNone(store.get_pending_reply(ADMIN))
        self.assertEqual(context.user_data.get("awaiting_admin_input"), True)

    def test_new_input_cancels_previous(self):
        context = make_context()
        context.user_data["awaiting_backup_input"] = "backup_group_id"
        asyncio.run(app.begin_admin_input(context, ADMIN, "awaiting_admin_input"))
        self.assertNotIn("awaiting_backup_input", context.user_data)

    def test_destination_change_is_owner_only(self):
        context = make_context()
        context.user_data["awaiting_backup_input"] = "backup_group_id"
        with patch.object(app, "is_admin", return_value=True), patch.object(app, "is_owner", return_value=False), \
                patch.object(app, "set_destination") as setter:
            update = make_update("-1009999999999", user_id=555)
            self.assertTrue(asyncio.run(app.handle_backup_text_input(update, context, "-1009999999999")))
            setter.assert_not_called()


class FinalReviewRegressionTests(base.Base):
    def test_broadcast_buttons_still_work(self):
        context = make_context()
        context.user_data["bc"] = {"selected": ["all"], "items": [1, 2], "collecting": True}
        update = make_update(app.BC_UNDO)
        handled = asyncio.run(app.handle_broadcast_text(update, context, app.BC_UNDO))
        self.assertTrue(handled)
        self.assertIn("bc", context.user_data)
        self.assertEqual(context.user_data["bc"]["items"], [1])

    def test_json_file_is_never_sent_as_anonymous_reply(self):
        self.pending()
        context = make_context()
        context.bot.copy_message = AsyncMock()
        update = make_update()
        update.message.document.file_name = app.DB_FILE
        update.message.forward_origin = None
        asyncio.run(app.handle_db_upload(update, context))
        context.bot.copy_message.assert_not_called()
        self.assertIn("pending_db_upload", context.user_data)  # مسیر تأیید جایگزینی، نه پاسخ


class WebhookTests(unittest.TestCase):
    def test_updates_are_queued_in_order_not_processed_concurrently(self):
        client = app.app.test_client()
        fake_app = MagicMock()
        fake_app.update_queue.put = AsyncMock()
        loop = asyncio.new_event_loop()
        import threading
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        try:
            with patch.object(app, "tg_app", fake_app), patch.object(app, "bot_loop", loop), \
                    patch.object(app, "updates_ready", True), patch.object(app, "WEBHOOK_SECRET", "s"), \
                    patch.object(app.Update, "de_json", return_value="UPDATE"):
                response = client.post("/webhook", json={"update_id": 1},
                                       headers={"X-Telegram-Bot-Api-Secret-Token": "s"})
            self.assertEqual(response.status_code, 200)
            fake_app.update_queue.put.assert_awaited_once_with("UPDATE")
            fake_app.process_update.assert_not_called()
        finally:
            loop.call_soon_threadsafe(loop.stop)

    def test_health_does_not_leak_errors(self):
        with patch.object(app, "bot_started", False), patch.object(app, "bot_start_error", "token 123:ABC"):
            body = app.app.test_client().get("/health").get_json()
        self.assertNotIn("error", body)

    def test_takhmin_serves_full_app(self):
        with patch.object(app, "is_visible", return_value=True):
            html = app.app.test_client().get("/takhmin").get_data(as_text=True)
        self.assertIn("section-konkur-riazi", html)
        self.assertIn("taraz_min", html)


class EditedMessageTests(unittest.TestCase):
    def test_private_filter_ignores_edited_messages(self):
        from telegram import Message, Chat, User, Update
        from datetime import datetime
        chat = Chat(1, "private")
        msg = Message(1, datetime.now(), chat, from_user=User(1, "u", False), text="سلام")
        edited = Update(1, edited_message=msg)
        fresh = Update(2, message=msg)
        f = app.filters.ChatType.PRIVATE & app.filters.UpdateType.MESSAGE
        self.assertFalse(f.check_update(edited))
        self.assertTrue(f.check_update(fresh))


class FileSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_bad_admin_entry_does_not_empty_the_list(self):
        path = os.path.join(self.tmp.name, "admins.json")
        with open(path, "w") as handle:
            json.dump({"admins": [222222, 333333, "-1001234"]}, handle)
        with patch.dict(os.environ, {"ADMINS_FILE": path}):
            self.assertEqual(set(admin_store.list_extra_admins()) - set(admin_store._env_ids()), {222222, 333333})

    def test_corrupt_admins_file_is_not_overwritten(self):
        path = os.path.join(self.tmp.name, "admins.json")
        with open(path, "w") as handle:
            handle.write("{broken")
        with patch.dict(os.environ, {"ADMINS_FILE": path}):
            with self.assertRaises(RuntimeError):
                admin_store._write_file([444444])
        with open(path) as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_corrupt_users_file_is_not_overwritten(self):
        path = os.path.join(self.tmp.name, "users.json")
        with open(path, "w") as handle:
            handle.write("{broken")
        with patch.object(broadcast, "USERS_FILE", path):
            broadcast.reset_user_cache()
            broadcast.add_user(42)
            broadcast.reset_user_cache()
        with open(path) as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_interrupted_broadcasts_are_marked(self):
        path = os.path.join(self.tmp.name, "broadcasts.json")
        with patch.object(broadcast, "HISTORY_FILE", path):
            bid = broadcast.create("x", 3)
            self.assertEqual(broadcast.mark_interrupted(), 1)
            self.assertEqual(broadcast.get(bid)["status"], "interrupted")


class TextTests(unittest.TestCase):
    def test_split_long_text(self):
        text = "\n".join("خط " + str(i) * 50 for i in range(300))
        parts = app.split_long_text(text)
        self.assertTrue(all(len(p) <= 4000 for p in parts))
        self.assertEqual("\n".join(parts), text)
        self.assertTrue(all(len(p) <= 4000 for p in app.split_long_text("ا" * 9000)))

    def test_too_long_form_is_rejected(self):
        self.assertIsNotNone(app.too_long_error("ا" * (app.MAX_USER_TEXT + 1)))
        self.assertIsNone(app.too_long_error("سلام"))


class WebAppValidationTests(unittest.TestCase):
    def run_payload(self, raw):
        import takhmin_taraz
        update = MagicMock()
        update.effective_message.web_app_data.data = raw
        update.effective_message.reply_text = AsyncMock()
        context = MagicMock()
        context.bot.send_message = AsyncMock()
        asyncio.run(takhmin_taraz.handle_webapp_data(update, context))
        return update

    def test_non_object_and_bad_field_get_a_reply_not_a_crash(self):
        for raw in ("[]", '"x"', '{"field": ["a"], "scores": []}'):
            with self.subTest(raw=raw):
                update = self.run_payload(raw)
                update.effective_message.reply_text.assert_awaited()


if __name__ == "__main__":
    unittest.main()
