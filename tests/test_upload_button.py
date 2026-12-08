import asyncio, json, unittest
from unittest.mock import AsyncMock, MagicMock

import test_high_severity as base
from test_high_severity import app, make_update, make_context
import admin_guide


class UploadButtonTests(base.Base):
    def send(self, name, context):
        async def download(path):
            with open(path, "w") as handle:
                handle.write('{"monthly_plan": [{"name": "new"}]}')
        update = make_update()
        update.message.document.file_name = name
        update.message.document.get_file = AsyncMock(return_value=MagicMock(download_to_drive=download))
        asyncio.run(app.handle_db_upload(update, context))
        return app.load_db()["monthly_plan"]

    def test_renamed_file_only_accepted_after_button(self):
        context = make_context()
        self.assertEqual(self.send("database (1).json", context), [])
        context.user_data["awaiting_backup_upload"] = True
        self.assertEqual(self.send("database (1).json", context), [{"name": "new"}])
        self.assertNotIn("awaiting_backup_upload", context.user_data)

    def test_any_text_cancels_waiting(self):
        context = make_context()
        context.user_data["awaiting_backup_upload"] = True
        asyncio.run(app.handle_text(make_update("بازگشت"), context))
        self.assertNotIn("awaiting_backup_upload", context.user_data)

    def test_guide_fits_telegram_limit(self):
        self.assertTrue(all(len(part) < 4096 for part in admin_guide.messages()))


if __name__ == "__main__":
    unittest.main()
