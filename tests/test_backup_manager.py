import asyncio
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace


def run(coro):
    return asyncio.run(coro)


def validate(path):
    import consultation_plans as cp
    with open(path, "r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not any(k in data for k in cp.LEGACY_DB_KEYS + cp.NEW_DB_KEYS):
        raise ValueError("no known registration lists found")
    return cp.normalize_database(data)


class FakeTelegramFile:
    def __init__(self, payload):
        self.payload = payload

    async def download_to_drive(self, path):
        with open(path, "wb") as handle:
            handle.write(self.payload)


class FakeBot:
    id = 999

    def __init__(self):
        self.sent, self.pinned, self.unpinned = [], [], []
        self.pinned_message = None
        self.files = {}
        self.fail_pin = False
        self.fail_send = False
        self.fail_get_chat = False
        self._next = 100

    async def send_document(self, chat_id, document, filename, caption, disable_notification):
        if self.fail_send:
            raise RuntimeError("send boom")
        self._next += 1
        self.sent.append(SimpleNamespace(chat_id=chat_id, data=document, filename=filename, caption=caption,
                                         message_id=self._next))
        self.files[f"f{self._next}"] = document
        return SimpleNamespace(message_id=self._next)

    async def pin_chat_message(self, chat_id, message_id, disable_notification):
        if self.fail_pin:
            raise RuntimeError("not enough rights")
        self.pinned.append(message_id)
        sent = next(m for m in self.sent if m.message_id == message_id)
        self.pinned_message = SimpleNamespace(
            message_id=message_id, caption=sent.caption, date=datetime.now(timezone.utc),
            document=SimpleNamespace(file_name=sent.filename, file_id=f"f{message_id}", file_size=len(sent.data)),
            from_user=SimpleNamespace(id=self.id))

    async def unpin_chat_message(self, chat_id, message_id):
        self.unpinned.append(message_id)

    async def get_chat(self, chat_id):
        if self.fail_get_chat:
            raise RuntimeError("network down")
        return SimpleNamespace(pinned_message=self.pinned_message)

    async def get_file(self, file_id):
        return FakeTelegramFile(self.files[file_id])


class BackupManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["BOT_SETTINGS_FILE"] = os.path.join(self.temp.name, "bot_settings.json")
        import menu_settings
        import backup_manager
        self.settings = menu_settings
        self.settings.SETTINGS_FILE = os.environ["BOT_SETTINGS_FILE"]
        self.bm = backup_manager
        self.bm.unblock_backups()
        self.db = os.path.join(self.temp.name, "database.json")
        self.bot = FakeBot()

    def tearDown(self):
        self.temp.cleanup()

    def write_db(self, rows=1, path=None, mtime=None):
        import consultation_plans as cp
        data = cp.normalize_database({"monthly_plan": [{"name": f"s{i}"} for i in range(rows)]})
        path = path or self.db
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        if mtime:
            os.utime(path, (mtime, mtime))
        return data

    def save(self, data):
        with open(self.db, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def restore(self, **kwargs):
        return run(self.bm.restore_latest_pinned(self.bot, -100, self.db, "database.json", validate, self.save, **kwargs))

    def backup(self):
        return run(self.bm.send_backup(self.bot, -100, self.db, "database.json"))

    # ---- send + pin ----
    def test_send_pins_and_unpins_previous(self):
        self.write_db(2)
        first = self.backup()
        self.assertTrue(first.ok and first.pinned)
        self.assertEqual(self.bot.sent[0].filename, "database.json")
        self.assertEqual(self.bot.unpinned, [])
        second = self.backup()
        self.assertEqual(self.bot.unpinned, [first.message_id])
        state = self.settings.get_backup_state()
        self.assertEqual(state["last_message_id"], second.message_id)
        self.assertTrue(state["last_pinned_ok"])

    def test_empty_database_is_never_pinned(self):
        self.write_db(0)
        outcome = self.backup()
        self.assertEqual(outcome.skipped, "empty_database")
        self.assertEqual(self.bot.sent, [])

    def test_missing_database_and_missing_group(self):
        self.assertEqual(self.backup().skipped, "no_database")
        self.write_db(1)
        self.assertEqual(run(self.bm.send_backup(self.bot, 0, self.db, "database.json")).skipped, "no_group")

    def test_pin_failure_is_reported_but_backup_still_sent(self):
        self.write_db(1)
        self.bot.fail_pin = True
        outcome = self.backup()
        self.assertTrue(outcome.ok)
        self.assertFalse(outcome.pinned)
        self.assertIn("پین نشد", outcome.error)
        self.assertFalse(self.settings.get_backup_state()["last_pinned_ok"])

    def test_send_failure_records_error(self):
        self.write_db(1)
        self.bot.fail_send = True
        outcome = self.backup()
        self.assertFalse(outcome.ok)
        self.assertIn("send boom", self.settings.get_backup_state()["last_error"])

    def test_blocked_backups_do_not_send(self):
        self.write_db(1)
        self.bm.block_backups("restore failed")
        outcome = self.backup()
        self.assertEqual(outcome.skipped, "blocked")
        self.assertEqual(self.bot.sent, [])

    def test_unknown_previous_pin_is_found_from_chat(self):
        self.write_db(1)
        self.bot.pinned_message = SimpleNamespace(
            message_id=7, date=datetime.now(timezone.utc),
            document=SimpleNamespace(file_name="database.json", file_id="x", file_size=1),
            from_user=SimpleNamespace(id=self.bot.id))
        self.backup()
        self.assertEqual(self.bot.unpinned, [7])

    # ---- restore ----
    def test_restore_when_local_missing(self):
        self.write_db(3)
        self.backup()
        os.unlink(self.db)
        outcome = self.restore()
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(outcome.local_state, "missing")
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 3)

    def test_restore_when_local_empty_keeps_copy(self):
        self.write_db(2)
        self.backup()
        self.write_db(0)
        outcome = self.restore()
        self.assertEqual(outcome.status, "restored")
        self.assertTrue(os.path.exists(outcome.backup_copy))
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 2)

    def test_restore_when_local_corrupt(self):
        self.write_db(2)
        self.backup()
        with open(self.db, "w") as handle:
            handle.write("{broken")
        outcome = self.restore()
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(outcome.local_state, "unreadable")
        with open(outcome.backup_copy) as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_newer_local_database_is_not_overwritten(self):
        self.write_db(2)
        self.backup()
        self.write_db(5, mtime=time.time() + 60)  # ثبت‌نام‌های بعد از آخرین بک‌آپ
        outcome = self.restore()
        self.assertEqual(outcome.status, "up_to_date")
        self.assertEqual(outcome.detail, "local_newer")
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 5)

    def test_identical_local_database_is_left_alone(self):
        self.write_db(2)
        self.backup()
        outcome = self.restore()
        self.assertEqual(outcome.status, "up_to_date")
        self.assertEqual(outcome.detail, "identical")

    def test_older_local_database_is_replaced_by_newer_pin(self):
        self.write_db(2)
        self.backup()
        self.write_db(1, mtime=time.time() - 3600)  # دیتابیس قدیمی روی دیسک
        outcome = self.restore()
        self.assertEqual(outcome.status, "restored")
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 2)

    def test_force_replaces_even_newer_local(self):
        self.write_db(2)
        self.backup()
        self.write_db(5, mtime=time.time() + 60)
        self.assertEqual(self.restore(force=True).status, "restored")
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 2)

    def test_restore_resumes_schedule_from_pin(self):
        self.write_db(2)
        self.backup()
        old = self.bot.pinned_message
        old.date = datetime.now(timezone.utc) - timedelta(minutes=20)
        os.unlink(self.db)
        os.unlink(self.settings.SETTINGS_FILE)  # دیسک موقت: تنظیمات هم پاک شده
        self.restore()
        state = self.settings.get_backup_state()
        self.assertEqual(state["last_message_id"], old.message_id)
        self.assertAlmostEqual(state["last_sent_at"], old.date.timestamp(), delta=1)

    def test_no_pin_or_foreign_pin_or_invalid_pin(self):
        self.write_db(1)
        self.assertEqual(self.restore().status, "no_pinned")
        self.bot.pinned_message = SimpleNamespace(message_id=1, date=datetime.now(timezone.utc), document=None, from_user=None)
        self.assertEqual(self.restore().status, "not_backup")
        # فایلی که کس دیگری (نه خود ربات) پین کرده پذیرفته نمی‌شود.
        self.bot.pinned_message = SimpleNamespace(
            message_id=2, date=datetime.now(timezone.utc),
            document=SimpleNamespace(file_name="database.json", file_id="bad", file_size=5),
            from_user=SimpleNamespace(id=12345))
        self.assertEqual(self.restore().status, "not_backup")
        self.bot.pinned_message = SimpleNamespace(
            message_id=2, date=datetime.now(timezone.utc),
            document=SimpleNamespace(file_name="database.json", file_id="bad", file_size=5),
            from_user=SimpleNamespace(id=self.bot.id))
        self.bot.files["bad"] = b"not json"
        outcome = self.restore()
        self.assertEqual(outcome.status, "invalid")
        self.assertEqual(len(validate(self.db)["monthly_plan"]), 1)  # دیتابیس محلی دست‌نخورده

    def test_api_failure_propagates_for_retry(self):
        self.bot.fail_get_chat = True
        with self.assertRaises(RuntimeError):
            self.restore()


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ["BOT_SETTINGS_FILE"] = os.path.join(self.temp.name, "bot_settings.json")
        import menu_settings
        self.s = menu_settings
        self.s.SETTINGS_FILE = os.environ["BOT_SETTINGS_FILE"]

    def tearDown(self):
        self.temp.cleanup()

    def test_defaults(self):
        self.assertEqual(self.s.backup_interval_minutes(), 60)
        self.assertTrue(self.s.feature_enabled("backup_auto_enabled"))
        self.assertTrue(self.s.feature_enabled("backup_restore_on_start"))
        self.assertIsNone(self.s.destination_override("backup_group_id"))

    def test_interval_validation_and_persian_digits(self):
        self.assertEqual(self.s.set_backup_interval("۹۰"), 90)
        self.assertEqual(self.s.backup_interval_minutes(), 90)
        for bad in ("4", "10081", "abc", "", None, True):
            with self.assertRaises(ValueError):
                self.s.set_backup_interval(bad)
        self.assertEqual(self.s.backup_interval_minutes(), 90)

    def test_destinations_set_clear_and_persian_digits(self):
        self.s.set_destination("backup_group_id", "−۱۰۰۱۲۳")
        self.assertEqual(self.s.destination_override("backup_group_id"), -100123)
        self.s.set_destination("messages_group_id", "-5")
        self.s.set_destination("backup_group_id", None)
        self.assertIsNone(self.s.destination_override("backup_group_id"))
        self.assertEqual(self.s.destination_override("messages_group_id"), -5)
        with self.assertRaises(ValueError):
            self.s.set_destination("backup_group_id", "0")
        with self.assertRaises(ValueError):
            self.s.set_destination("nope", "1")

    def test_other_settings_survive_new_writes(self):
        self.s.set_visibility("monthly_plan", False)
        self.s.set_membership_value("group_id", "-100")
        self.s.set_backup_interval(30)
        self.s.set_destination("backup_group_id", -9)
        self.s.update_backup_state(last_message_id=5, last_sent_at=1.5, last_pinned_ok=True, last_error="")
        loaded = self.s.load_settings()
        self.assertFalse(loaded["menu_visibility"]["monthly_plan"])
        self.assertEqual(loaded["membership"]["group_id"], -100)
        self.assertEqual(loaded["backup"]["interval_minutes"], 30)
        self.assertEqual(loaded["backup_state"]["last_message_id"], 5)

    def test_old_settings_file_loads(self):
        with open(self.s.SETTINGS_FILE, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 2, "menu_visibility": {}, "feature_flags": {"free_analysis_enabled": True}}, handle)
        loaded = self.s.load_settings()
        self.assertTrue(loaded["feature_flags"]["free_analysis_enabled"])
        self.assertEqual(loaded["backup"]["interval_minutes"], 60)


if __name__ == "__main__":
    unittest.main()
