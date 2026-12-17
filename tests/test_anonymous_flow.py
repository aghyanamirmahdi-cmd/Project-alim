import asyncio, unittest
from unittest.mock import AsyncMock, MagicMock

from test_admin_management import ADMIN, EXTRA, USER, Base, app, anon, make_context, store


class FlowTests(Base):
    def make(self):
        mid = anon.create_message(101)
        anon.update_delivery(mid, -100, 7)
        return mid

    def group_reply(self, user, context):
        update = MagicMock()
        update.effective_user.id = user
        update.effective_user.full_name = "Ali"
        update.effective_chat.id = -100
        update.effective_message.reply_to_message.message_id = 7
        update.effective_message.text = "سلام"
        update.effective_message.reply_text = AsyncMock()
        asyncio.run(app.handle_group_reply(update, context))

    def test_group_reply_only_by_holder_and_status_saved(self):
        store.add_admin(EXTRA)
        mid, context = self.make(), make_context()
        context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=55))
        self.group_reply(ADMIN, context)  # بدون زدن دکمه
        self.callback(f"anon_here:{mid}")
        self.group_reply(EXTRA, context)
        context.bot.send_message.assert_not_called()
        self.group_reply(ADMIN, context)
        record = anon.get_message(mid)
        self.assertEqual((record["status"], record["replied_where"], record["replied_name"]),
                         ("replied", "group", "Ali"))
        context.bot.delete_message = AsyncMock()
        self.callback(f"anon_urdel:{mid}", user=101, context=context)
        context.bot.delete_message.assert_awaited_with(chat_id=101, message_id=55)

    def test_only_sender_can_delete_own_message(self):
        mid = self.make()
        self.callback(f"anon_mineok:{mid}", user=USER)
        self.assertEqual(anon.get_message(mid)["status"], "sent")
        context = make_context()
        context.bot.delete_message = AsyncMock()
        self.callback(f"anon_mineok:{mid}", user=101, context=context)
        self.assertEqual(anon.get_message(mid)["status"], "deleted")

    def test_regular_user_cannot_use_group_buttons(self):
        mid = self.make()
        self.callback(f"anon_gdelok:{mid}", user=USER)
        self.assertEqual(anon.get_message(mid)["status"], "sent")


if __name__ == "__main__":
    unittest.main()
