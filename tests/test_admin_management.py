"""Tests for owner-managed extra admins."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_high_severity import ADMIN, app, make_context, make_update
import admins as store
import anonymous_messages as anon
import menu_settings as ms

EXTRA = 4242
USER = 5


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {
            "ADMINS_FILE": os.path.join(self.tmp.name, "admins.json"), "EXTRA_ADMIN_IDS": ""})
        self.env.start()
        self.old = (ms.SETTINGS_FILE, anon.STORE_FILE, app.ADMIN_ID)
        ms.SETTINGS_FILE = os.path.join(self.tmp.name, "bot_settings.json")
        anon.STORE_FILE = os.path.join(self.tmp.name, "anon.json")
        app.ADMIN_ID = ADMIN

    def tearDown(self):
        ms.SETTINGS_FILE, anon.STORE_FILE, app.ADMIN_ID = self.old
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
    def test_add_persist_exists_owner_and_remove(self):
        self.assertEqual(store.add_admin(EXTRA, owner_id=ADMIN), "added")
        self.assertEqual(store.add_admin(str(EXTRA), owner_id=ADMIN), "exists")
        self.assertEqual(store.add_admin(ADMIN, owner_id=ADMIN), "owner")
        self.assertTrue(store.is_extra_admin(EXTRA))
        self.assertEqual(store.remove_admin(EXTRA), "removed")
        self.assertFalse(store.is_extra_admin(EXTRA))
        self.assertEqual(store.remove_admin(EXTRA), "missing")

    def test_persian_digits_and_invisible_marks(self):
        self.assertEqual(store.parse_user_id("\u200f۱۲۳۴۵۶ "), 123456)

    def test_invalid_ids_rejected(self):
        for bad in ("abc", "-5", "0", "12", "1.5", "", True, "99999999999999999999"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                store.add_admin(bad)
        self.assertEqual(store.list_extra_admins(), {})

    def test_env_admins_work_and_cannot_be_removed(self):
        with patch.dict(os.environ, {"EXTRA_ADMIN_IDS": f"{EXTRA}, bad 777777"}):
            self.assertTrue(store.is_extra_admin(EXTRA))
            self.assertTrue(store.is_extra_admin(777777))
            self.assertEqual(store.remove_admin(EXTRA), "env")
            self.assertEqual(store.list_extra_admins()[EXTRA], "env")

    def test_corrupt_file_means_no_extra_admins(self):
        with open(os.environ["ADMINS_FILE"], "w") as handle:
            handle.write("{not json")
        self.assertFalse(store.is_extra_admin(EXTRA))


class AccessTests(Base):
    def test_is_admin_and_is_owner(self):
        store.add_admin(EXTRA)
        self.assertTrue(app.is_owner(ADMIN) and app.is_admin(ADMIN))
        self.assertTrue(app.is_admin(EXTRA) and not app.is_owner(EXTRA))
        self.assertFalse(app.is_admin(USER))

    def test_owner_not_configured_means_nobody_is_owner(self):
        app.ADMIN_ID = 0
        self.assertFalse(app.is_owner(0))

    def test_admins_button_follows_permission(self):
        store.add_admin(EXTRA)
        labels = lambda kb: [row[0] for row in kb.call_args.args[0]]
        with patch.object(app, "ReplyKeyboardMarkup") as kb:
            app.get_admin_keyboard(ADMIN)
            self.assertIn("مدیریت ادمین‌ها", labels(kb))
            app.get_admin_keyboard(EXTRA)
            self.assertNotIn("مدیریت ادمین‌ها", labels(kb))
            store.set_manager(EXTRA, True)
            app.get_admin_keyboard(EXTRA)
            self.assertIn("مدیریت ادمین‌ها", labels(kb))
            self.assertIn(app.BACKUP_PANEL_BUTTON, labels(kb))
            app.get_admin_keyboard()
            self.assertIn("مدیریت ادمین‌ها", labels(kb))

    def test_extra_admin_skips_membership_lock(self):
        store.add_admin(EXTRA)
        update = MagicMock()
        update.effective_user.id = EXTRA
        self.assertTrue(asyncio.run(app.check_member(update, MagicMock())))

    def test_extra_admin_start_shows_panel(self):
        store.add_admin(EXTRA)
        update = make_update("/start", EXTRA)
        asyncio.run(app.start(update, make_context()))
        self.assertIn("پنل مدیریت", update.message.reply_text.call_args.args[0])

    def test_extra_admin_can_use_menu_management_but_not_admin_management(self):
        store.add_admin(EXTRA)
        update, _ = self.text("مدیریت منو و امکانات", user=EXTRA)
        self.assertIn("مدیریت منو", update.message.reply_text.call_args.args[0])
        update, _ = self.text("مدیریت ادمین‌ها", user=EXTRA)
        self.assertIn("فقط مالک", update.message.reply_text.call_args.args[0])

    def test_regular_user_gets_no_admin_features(self):
        update, _ = self.text("مدیریت ادمین‌ها", user=USER)
        self.assertNotIn("مالک ربات می‌تواند", update.message.reply_text.call_args.args[0] if update.message.reply_text.await_count else "")
        query, _ = self.callback("adm_add", user=USER)
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))

    def test_db_upload_allowed_for_extra_admin_but_not_users(self):
        store.add_admin(EXTRA)
        update = make_update(None, EXTRA)
        update.message.document.file_name = "other.json"
        asyncio.run(app.handle_db_upload(update, make_context()))
        update.message.reply_text.assert_awaited()  # ادمین پردازش می‌شود (نام فایل اشتباه است)
        update = make_update(None, USER)
        update.message.document.file_name = "other.json"
        asyncio.run(app.handle_db_upload(update, make_context()))
        update.message.reply_text.assert_not_awaited()


class OwnerFlowTests(Base):
    def test_panel_lists_admins_with_delete_buttons(self):
        store.add_admin(EXTRA)
        update, _ = self.text("مدیریت ادمین‌ها")
        shown = update.message.reply_text.call_args.args[0]
        self.assertIn(str(EXTRA), shown)

    def test_extra_admin_can_manage_admins_but_not_remove_owner(self):
        store.add_admin(EXTRA)
        query, context = self.callback("adm_add", user=EXTRA)
        self.assertNotIn("awaiting_admin_input", context.user_data)
        self.callback(f"adm_perm:{EXTRA}:1", user=EXTRA)  # خودش نمی‌تواند بگیرد
        self.assertFalse(store.is_manager(EXTRA))
        self.callback(f"adm_perm:{EXTRA}:1")
        _, context = self.callback("adm_add", user=EXTRA)
        self.assertTrue(context.user_data["awaiting_admin_input"])
        self.assertEqual(store.add_admin(ADMIN, owner_id=ADMIN), "owner")

    def test_add_flow_by_id_notifies_new_admin(self):
        _, context = self.callback("adm_add")
        self.assertTrue(context.user_data["awaiting_admin_input"])
        update, _ = self.text("۴۲۴۲", context=context)
        self.assertTrue(store.is_extra_admin(4242))
        self.assertNotIn("awaiting_admin_input", context.user_data)
        sent_to = [c.kwargs["chat_id"] for c in context.bot.send_message.call_args_list]
        self.assertIn(4242, sent_to)

    def test_add_flow_by_forwarded_message(self):
        _, context = self.callback("adm_add")
        update = make_update("hello", ADMIN)
        update.message.forward_origin.sender_user.id = 31337
        asyncio.run(app.handle_text(update, context))
        self.assertTrue(store.is_extra_admin(31337))

    def test_invalid_input_keeps_waiting(self):
        _, context = self.callback("adm_add")
        update, _ = self.text("not an id", context=context)
        self.assertTrue(context.user_data["awaiting_admin_input"])
        self.assertEqual(store.list_extra_admins(), {})
        self.assertIn("نامعتبر", update.message.reply_text.call_args.args[0])

    def test_back_cancels(self):
        _, context = self.callback("adm_add")
        self.text("بازگشت", context=context)
        self.assertNotIn("awaiting_admin_input", context.user_data)
        self.assertEqual(store.list_extra_admins(), {})

    def test_adding_owner_or_duplicate_is_reported(self):
        app.ADMIN_ID = 123456789  # شناسهٔ واقع‌گرایانه (حداقل ۴ رقم)
        _, context = self.callback("adm_add", user=123456789)
        update, _ = self.text("123456789", user=123456789, context=context)
        self.assertEqual(store.list_extra_admins(), {})
        self.assertIn("مالک", update.message.reply_text.call_args_list[0].args[0])

    def test_notification_failure_is_reported_but_admin_is_saved(self):
        _, context = self.callback("adm_add")
        context.bot.send_message = AsyncMock(side_effect=RuntimeError("blocked"))
        update, _ = self.text("4242", context=context)
        self.assertTrue(store.is_extra_admin(4242))
        self.assertTrue(any("Start" in c.args[0] for c in update.message.reply_text.call_args_list))

    def test_manager_removes_regular_admin_but_not_manager(self):
        for uid in (EXTRA, 5555, 6666):
            store.add_admin(uid)
        store.set_manager(EXTRA, True)
        store.set_manager(5555, True)
        self.callback("adm_del:5555", user=EXTRA)
        self.assertTrue(store.is_extra_admin(5555))
        self.callback("adm_del:6666", user=EXTRA)
        self.assertFalse(store.is_extra_admin(6666))
        self.callback("adm_del:5555")
        store.add_admin(5555)
        self.assertFalse(store.is_manager(5555))

    def test_anonymous_reply_is_locked_to_first_admin(self):
        store.add_admin(EXTRA)
        mid = anon.create_message(101)
        anon.update_delivery(mid, -100, 1)
        self.callback(f"anon_reply:{mid}", user=EXTRA)
        query, _ = self.callback(f"anon_reply:{mid}")
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
        self.assertIsNone(anon.get_pending_reply(ADMIN))
        query, _ = self.callback(f"anon_reply:{mid}", user=USER)
        self.assertIsNone(anon.get_pending_reply(USER))
        store.remove_admin(EXTRA)
        self.callback(f"anon_reply:{mid}")
        self.assertEqual(anon.reply_holder(mid), ADMIN)

    def test_remove_callback(self):
        store.add_admin(EXTRA)
        query, _ = self.callback(f"adm_del:{EXTRA}")
        self.assertFalse(store.is_extra_admin(EXTRA))
        query.edit_message_text.assert_awaited()

    def test_remove_env_admin_is_refused(self):
        with patch.dict(os.environ, {"EXTRA_ADMIN_IDS": str(EXTRA)}):
            query, _ = self.callback(f"adm_del:{EXTRA}")
            self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))
            self.assertTrue(store.is_extra_admin(EXTRA))

    def test_bad_delete_payload(self):
        query, _ = self.callback("adm_del:abc")
        self.assertTrue(query.answer.call_args.kwargs.get("show_alert"))


class AnonymousReplyPerAdminTests(Base):
    def test_extra_admin_reply_state_is_their_own(self):
        store.add_admin(EXTRA)
        message_id = anon.create_message(101)
        anon.update_delivery(message_id, -1, 1)
        _, context = self.callback(f"anon_reply:{message_id}", user=EXTRA)
        self.assertEqual(anon.get_pending_reply(EXTRA), message_id)
        self.assertIsNone(anon.get_pending_reply(ADMIN))
        self.assertEqual(context.bot.send_message.call_args.kwargs["chat_id"], EXTRA)


class MyIdTests(Base):
    def test_myid_replies_with_user_id(self):
        update = make_update("/myid", USER)
        asyncio.run(app.my_id(update, make_context()))
        self.assertIn(str(USER), update.message.reply_text.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
