"""تست‌های امنیتی ۱۴ دسامبر: امضای بک‌آپ، محدودیت دسترسی ادمین معمولی، فایل json ناشناس، نرخ، هدرها."""
import asyncio
import json
import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from test_admin_management import ADMIN, EXTRA, USER, Base, app, make_context, make_update, store
import backup_manager
import full_backup
import menu_settings as ms


class BackupSignatureTests(unittest.TestCase):
    def test_sign_and_verify(self):
        with patch.dict(os.environ, {"BOT_TOKEN": "1:abc"}):
            data = backup_manager.sign_backup({"monthly_plan": [], "_bot_files": {"admins": {"admins": [1]}}})
            self.assertTrue(backup_manager.verify_backup(data))
            data["_bot_files"]["admins"]["admins"].append(2)
            self.assertFalse(backup_manager.verify_backup(data))
            self.assertIsNone(backup_manager.verify_backup({"monthly_plan": []}))


class RoutingProtectionTests(Base):
    def test_non_owner_apply_keeps_destinations_and_admins(self):
        ms.set_destination("backup_group_id", "-1001")
        store.add_admin(EXTRA, owner_id=ADMIN)
        evil = {"settings": {"destinations": {"backup_group_id": -1009}, "membership": {"group_id": -1009}},
                "admins": {"admins": [EXTRA, 77777], "managers": [EXTRA]}}
        full_backup.apply(evil, include_admins=False)
        self.assertEqual(ms.destination_override("backup_group_id"), -1001)
        self.assertIsNone(ms.load_settings()["membership"].get("group_id"))
        self.assertFalse(store.is_extra_admin(77777))

    def test_untrusted_bundle_cannot_change_admins_even_as_owner(self):
        app.restore_bundle({"monthly_plan": [], "_untrusted": True,
                            "_bot_files": {"admins": {"admins": [77777], "managers": [77777]}}}, include_admins=True)
        self.assertFalse(store.is_extra_admin(77777))

    def test_plain_admin_cannot_restore_or_toggle_or_upload(self):
        store.add_admin(EXTRA, owner_id=ADMIN)
        for data in ("bk_restore", "bk_restore_yes", "bk_toggle:auto", "bk_upload"):
            q, _ = self.callback(data, user=EXTRA)
            self.assertIn("مالک", q.answer.await_args.args[0], data)

    def test_messages_group_cannot_equal_backup_group(self):
        ms.set_destination("backup_group_id", "-100555")
        context = make_context()
        context.user_data["awaiting_backup_input"] = "messages_group_id"
        update, _ = self.text("-100555", context=context)
        self.assertIsNone(ms.destination_override("messages_group_id"))


class RestoreGateTests(unittest.TestCase):
    def _bot(self, payload, caption="📦 بک‌آپ خودکار", reply_markup=None):
        bot = SimpleNamespace(id=42)
        pinned = SimpleNamespace(message_id=5, date=datetime.now(timezone.utc), caption=caption, reply_markup=reply_markup,
                                 from_user=SimpleNamespace(id=42),
                                 document=SimpleNamespace(file_name="database.json", file_id="f", file_size=10))

        async def get_chat(cid):
            return SimpleNamespace(pinned_message=pinned)

        async def get_file(fid):
            async def dl(path):
                with open(path, "w", encoding="utf-8") as h:
                    json.dump(payload, h)
            return SimpleNamespace(download_to_drive=dl)
        bot.get_chat, bot.get_file = get_chat, get_file
        return bot

    def _restore(self, bot, tmp):
        written = []
        with patch.object(backup_manager.settings_store, "update_backup_state"):
            out = asyncio.run(backup_manager.restore_latest_pinned(
                bot, -1, os.path.join(tmp, "database.json"), "database.json", app.read_uploaded_db, written.append))
        return out, written

    def test_relayed_anonymous_file_is_rejected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BOT_TOKEN": "1:abc"}):
            out, written = self._restore(self._bot({"monthly_plan": []}, caption="", reply_markup=object()), tmp)
            self.assertEqual(out.status, "not_backup")
            forged = {"monthly_plan": [], "_sig": "00" * 32}
            out, _ = self._restore(self._bot(forged), tmp)
            self.assertEqual(out.status, "invalid")
            good = backup_manager.sign_backup({"monthly_plan": [{"name": "x"}]})
            out, written = self._restore(self._bot(good), tmp)
            self.assertEqual(out.status, "restored")
            self.assertNotIn("_untrusted", written[-1])
            out, written = self._restore(self._bot({"monthly_plan": [{"name": "legacy"}]}), tmp)
            self.assertTrue(written[-1].get("_untrusted"))


class AbuseLimitTests(Base):
    def test_anonymous_rate_limit(self):
        app._anon_times.clear()
        self.assertTrue(app.anon_rate_ok(5))
        self.assertFalse(app.anon_rate_ok(5))

    def test_json_not_accepted_as_anonymous_media(self):
        context = make_context()
        context.user_data["waiting_for_anonymous_message"] = True
        update = MagicMock()
        update.effective_user.id = USER
        update.effective_message.document.file_name = "database.json"
        update.effective_message.reply_text = AsyncMock()
        with patch.object(app, "collect_broadcast_item", AsyncMock(return_value=False)), \
                patch.object(app, "try_admin_media_reply", AsyncMock(return_value=False)), \
                patch.object(app, "is_visible", return_value=True):
            asyncio.run(app.handle_anonymous_media(update, context))
        context.bot.copy_message.assert_not_called()


class HeaderTests(unittest.TestCase):
    def test_security_headers(self):
        r = app.app.test_client().get("/")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors", r.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
