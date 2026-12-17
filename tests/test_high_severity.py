"""Tests for FIX_LIST items 1-3. The telegram package is stubbed when not installed."""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

if importlib.util.find_spec("telegram") is None:
    for name in ("telegram", "telegram.ext"):
        sys.modules[name] = MagicMock()

import app
import anonymous_messages as store

ADMIN = 999


def make_update(text=None, user_id=ADMIN):
    update = MagicMock()
    update.effective_user.id = user_id
    update.effective_user.username = "u"
    update.effective_user.full_name = "u"
    update.message.text = text
    update.message.reply_text = AsyncMock()
    return update


def make_context():
    context = MagicMock()
    context.user_data = {"bot_session_id": app.BOT_SESSION_ID}
    context.bot.send_message = AsyncMock()
    return context


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (store.STORE_FILE, app.ADMIN_ID, app.DB_FILE, app.BACKUP_GROUP_ID)
        store.STORE_FILE = os.path.join(self.tmp.name, "anon.json")
        app.ADMIN_ID = ADMIN
        app.DB_FILE = os.path.join(self.tmp.name, "database.json")
        app.BACKUP_GROUP_ID = 0

    def tearDown(self):
        store.STORE_FILE, app.ADMIN_ID, app.DB_FILE, app.BACKUP_GROUP_ID = self.old
        self.tmp.cleanup()

    def pending(self):
        message_id = store.create_message(101)
        store.update_delivery(message_id, -1, 1)
        store.set_pending_reply(ADMIN, message_id)


class PendingReplyTests(Base):
    def test_buttons_cancel_and_are_not_sent(self):
        labels = ["بازگشت", "/help", *app.ADMIN_PANEL_BUTTONS,
                  *(item["label"] for item in app.MENU_ITEMS.values())]
        for text in labels:
            with self.subTest(text=text):
                self.pending()
                context = make_context()
                asyncio.run(app.handle_text(make_update(text), context))
                self.assertIsNone(store.get_pending_reply(ADMIN))
                self.assertFalse([c for c in context.bot.send_message.call_args_list
                                  if c.kwargs.get("chat_id") == 101])

    def test_normal_text_is_still_delivered(self):
        self.pending()
        context = make_context()
        asyncio.run(app.handle_text(make_update("سلام"), context))
        self.assertEqual(context.bot.send_message.call_args_list[0].kwargs["chat_id"], 101)

    def test_start_and_other_commands_clear_pending(self):
        for handler in (app.start, app.handle_other_command):
            self.pending()
            asyncio.run(handler(make_update("/x"), make_context()))
            self.assertIsNone(store.get_pending_reply(ADMIN))


class UploadTests(Base):
    def upload(self, content):
        with open(app.DB_FILE, "w") as handle:
            json.dump({"monthly_plan": [{"name": "old"}]}, handle)

        async def download(path):
            with open(path, "w") as handle:
                handle.write(content)

        update = make_update()
        update.message.document.file_name = app.DB_FILE
        context = make_context()
        context.bot.get_file = AsyncMock(return_value=MagicMock(download_to_drive=download))
        context.user_data["awaiting_backup_upload"] = True
        asyncio.run(app.handle_db_upload(update, context))
        with open(app.DB_FILE) as handle:
            return json.load(handle), update, context

    def test_forwarded_db_without_button_needs_confirmation(self):
        with open(app.DB_FILE, "w") as handle:
            json.dump({"monthly_plan": [{"name": "old"}]}, handle)

        async def download(path):
            with open(path, "w") as handle:
                handle.write('{"monthly_plan": [{"name": "new"}]}')

        update = make_update()
        update.message.document.file_name = app.DB_FILE
        update.message.forward_origin = None
        context = make_context()
        context.bot.get_file = AsyncMock(return_value=MagicMock(download_to_drive=download))
        asyncio.run(app.handle_db_upload(update, context))
        self.assertEqual(app.load_db()["monthly_plan"], [{"name": "old"}])  # هنوز جایگزین نشده
        self.assertIn("pending_db_upload", context.user_data)
        query = MagicMock()
        query.from_user.id = ADMIN
        query.data = "bk_upfile_no:wrong-token"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        cb = MagicMock(callback_query=query, effective_user=query.from_user)
        asyncio.run(app.handle_backup_callback(cb, context))
        self.assertEqual(app.load_db()["monthly_plan"], [{"name": "old"}])  # توکن نادرست اثری ندارد
        query.data = "bk_upfile_yes:" + context.user_data["pending_db_upload"]["token"]
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        cb = MagicMock(callback_query=query, effective_user=query.from_user)
        asyncio.run(app.handle_backup_callback(cb, context))
        self.assertEqual(app.load_db()["monthly_plan"], [{"name": "new"}])
        self.assertNotIn("pending_db_upload", context.user_data)

    def test_invalid_files_leave_database_untouched(self):
        for bad in ("{broken", "[]", "{}", '{"monthly_plan": 5}', '{"free_analysis": [1]}'):
            with self.subTest(bad=bad):
                db, _, _ = self.upload(bad)
                self.assertEqual(db["monthly_plan"], [{"name": "old"}])

    def test_valid_file_replaces_with_backup_and_no_group(self):
        db, update, context = self.upload('{"monthly_plan": [{"name": "new"}]}')
        self.assertEqual(db["monthly_plan"], [{"name": "new"}])
        self.assertTrue([f for f in os.listdir(self.tmp.name)
                         if f.endswith(".bak") and "pre_migration" not in f])
        self.assertIn("✅", update.message.reply_text.call_args.args[0])
        self.assertEqual(update.message.reply_text.call_count, 1)
        context.bot.send_message.assert_not_called()


class StaticTests(unittest.TestCase):
    def test_html_blocked_images_served(self):
        client = app.app.test_client()
        for name in ("rank.html", "reshteh.html", "takhmin.html", "RANK.HTML", "..%2Fapp.py"):
            self.assertEqual(client.get(f"/static/{name}").status_code, 404, name)
        self.assertEqual(client.get("/static/math.jpg").status_code, 200)


if __name__ == "__main__":
    unittest.main()
