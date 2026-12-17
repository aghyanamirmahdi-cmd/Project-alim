import importlib
import os
import tempfile
import unittest

import anonymous_messages as store


class AnonymousMessageStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = store.STORE_FILE
        store.STORE_FILE = os.path.join(self.tmp.name, "anonymous_messages.json")

    def tearDown(self):
        store.STORE_FILE = self.old_path
        self.tmp.cleanup()

    def sent_message(self, user_id):
        message_id = store.create_message(user_id)
        self.assertTrue(store.update_delivery(message_id, -100123, 700 + user_id))
        return message_id

    def test_multiple_users_get_unique_isolated_ids(self):
        first = self.sent_message(101)
        second = self.sent_message(202)
        self.assertNotEqual(first, second)
        self.assertEqual(store.get_message(first)["user_id"], 101)
        self.assertEqual(store.get_message(second)["user_id"], 202)

    def test_old_message_can_be_replied_to(self):
        message_id = self.sent_message(303)
        self.assertTrue(store.set_pending_reply(999, message_id))
        target = store.complete_reply(999, message_id)
        self.assertEqual(target["user_id"], 303)
        self.assertEqual(target["group_message_id"], 1003)
        self.assertIsNone(store.get_pending_reply(999))

    def test_sequential_replies_do_not_cross(self):
        first = self.sent_message(11)
        second = self.sent_message(22)
        self.assertTrue(store.set_pending_reply(999, first))
        self.assertTrue(store.set_pending_reply(999, second))
        target = store.complete_reply(999, second)
        self.assertEqual(target["user_id"], 22)
        self.assertEqual(store.get_message(first)["status"], "sent")

    def test_cancel_clears_pending_reply(self):
        message_id = self.sent_message(44)
        store.set_pending_reply(999, message_id)
        store.clear_pending_reply(999)
        self.assertIsNone(store.get_pending_reply(999))

    def test_pending_reply_survives_module_restart(self):
        message_id = self.sent_message(55)
        store.set_pending_reply(999, message_id)
        persisted_path = store.STORE_FILE
        reloaded = importlib.reload(store)
        reloaded.STORE_FILE = persisted_path
        try:
            self.assertEqual(reloaded.get_pending_reply(999), message_id)
            self.assertEqual(reloaded.get_message(message_id)["user_id"], 55)
        finally:
            reloaded.STORE_FILE = self.old_path
            # Restore the module's path for test cleanup.
            store.STORE_FILE = self.old_path

    def test_untrusted_or_unknown_id_cannot_become_pending_target(self):
        self.assertFalse(store.set_pending_reply(999, "not-a-real-message-id"))

    def test_failed_or_unsent_message_cannot_be_replied_to(self):
        message_id = store.create_message(66)
        self.assertFalse(store.set_pending_reply(999, message_id))


if __name__ == "__main__":
    unittest.main()
