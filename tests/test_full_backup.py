import asyncio, json, os, tempfile, unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_admin_management import Base, EXTRA, app, store
import full_backup, bot_messages, menu_settings as ms, backup_manager as bm


class FullBackupTests(Base):
    def setUp(self):
        super().setUp()
        self.messages = patch.dict(os.environ, {"CUSTOM_MESSAGES_FILE": os.path.join(self.tmp.name, "m.json")})
        self.messages.start()
        self.db = os.path.join(self.tmp.name, "database.json")
        with open(self.db, "w") as handle:
            json.dump({"monthly_plan": []}, handle)

    def tearDown(self):
        self.messages.stop()
        super().tearDown()

    def test_settings_only_manual_backup_is_sent_and_restorable(self):
        store.add_admin(EXTRA)
        bot_messages.set_message("welcome", "hi")
        bot = MagicMock(send_document=AsyncMock(return_value=MagicMock(message_id=3)),
                        pin_chat_message=AsyncMock(), get_chat=AsyncMock(return_value=MagicMock(pinned_message=None)))
        outcome = asyncio.run(bm.send_backup(bot, -1, self.db, "database.json", label="دستی",
                                             extras=full_backup.collect))
        self.assertTrue(outcome.ok)
        files = json.loads(bot.send_document.call_args.kwargs["document"])["_bot_files"]
        store.remove_admin(EXTRA)
        bot_messages.set_message("welcome", "changed")
        full_backup.apply(files, include_admins=False)
        self.assertEqual(bot_messages.get("welcome"), "hi")
        self.assertFalse(store.is_extra_admin(EXTRA))
        full_backup.apply(files, include_admins=True)
        self.assertTrue(store.is_extra_admin(EXTRA))


if __name__ == "__main__":
    unittest.main()
