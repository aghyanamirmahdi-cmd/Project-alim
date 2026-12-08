import asyncio, os, unittest
from unittest.mock import AsyncMock, MagicMock

import test_high_severity as base
from test_high_severity import app, make_update, make_context, ADMIN
import broadcast


class BroadcastTests(base.Base):
    def setUp(self):
        super().setUp()
        self.files = (broadcast.USERS_FILE, broadcast.HISTORY_FILE, broadcast.SEND_DELAY)
        broadcast.USERS_FILE = os.path.join(self.tmp.name, "users.json")
        broadcast.HISTORY_FILE = os.path.join(self.tmp.name, "bc.json")
        broadcast.SEND_DELAY = 0

    def tearDown(self):
        broadcast.USERS_FILE, broadcast.HISTORY_FILE, broadcast.SEND_DELAY = self.files
        super().tearDown()

    def test_audiences(self):
        broadcast.add_user(1)
        db = {"monthly_plan": [{"id": 2, "plan": "استارت"}, {"id": 3, "plan": "استارت", "followup_status": "cancelled"}],
              "psychology_session": [{"id": 4}]}
        self.assertEqual(broadcast.recipients(["all"], db), [1, 2, 3, 4])
        self.assertEqual(broadcast.recipients(["m_start"], db), [2])
        self.assertEqual(broadcast.recipients(["m_pitstop", "psychology_session"], db), [4])

    def test_send_then_delete(self):
        bot = MagicMock()
        bot.copy_messages = AsyncMock(side_effect=[[MagicMock(message_id=50)], Exception("blocked")])
        bot.delete_messages = AsyncMock()
        bid = broadcast.create("x", 2)
        asyncio.run(broadcast.send(bot, bid, ADMIN, [7], [1, 2]))
        self.assertEqual(broadcast.get(bid)["sent"], {"1": [50]})
        self.assertEqual(asyncio.run(broadcast.delete(bot, bid)), (1, 0))
        self.assertEqual(broadcast.get(bid)["status"], "deleted")

    def test_draft_collects_and_cancels(self):
        context = make_context()
        context.user_data["bc"] = {"selected": ["all"], "items": [], "collecting": True}
        update = make_update("سلام")
        update.message.message_id = 11
        update.message.media_group_id = None
        asyncio.run(app.handle_text(update, context))
        self.assertEqual(context.user_data["bc"]["items"], [11])
        asyncio.run(app.handle_text(make_update(app.BC_CANCEL), context))
        self.assertNotIn("bc", context.user_data)


if __name__ == "__main__":
    unittest.main()
