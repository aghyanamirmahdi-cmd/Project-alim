"""تست بازگشت (regression) برای ۱۰ باگی که در بازبینی ۲۷ آذر ۱۴۰۵ پیدا و رفع شد."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from test_admin_management import ADMIN, USER, Base, app, make_context, make_update  # noqa: F401
import anonymous_messages as anon
import menu_settings as ms
import takhmin_taraz
from consultation_plans import extract_full_name
import test_exam


class AnonRateRefundTests(Base):
    """باگ ۱ و ۲: ارسال ناموفق پیام ناشناس (متن یا رسانه) نباید از سهمیهٔ کاربر کم کند."""

    def setUp(self):
        super().setUp()
        app._anon_times.clear()

    def test_failed_text_delivery_keeps_the_retry_possible(self):
        context = make_context()
        context.user_data["waiting_for_anonymous_message"] = True
        with patch.object(app, "get_messages_group_id", return_value=0):
            asyncio.run(app.handle_text(make_update("سلام، این یک پیام آزمایشی است", USER), context))
        self.assertTrue(context.user_data.get("waiting_for_anonymous_message"))
        self.assertTrue(app.anon_rate_ok(USER), "تلاش دوباره بلافاصله بعد از شکست باید ممکن باشد")

    def test_failed_media_delivery_keeps_the_retry_possible(self):
        update = MagicMock()
        update.effective_user.id = USER
        update.effective_message.document = None
        update.effective_message.reply_text = AsyncMock()
        context = make_context()
        context.user_data["waiting_for_anonymous_message"] = True
        with patch.object(app, "get_messages_group_id", return_value=0):
            asyncio.run(app.handle_anonymous_media(update, context))
        self.assertTrue(app.anon_rate_ok(USER))

    def test_successful_send_still_counts(self):
        context = make_context()
        context.user_data["waiting_for_anonymous_message"] = True
        context.bot.send_message = AsyncMock(return_value=MagicMock(message_id=7))
        with patch.object(app, "get_messages_group_id", return_value=-100):
            asyncio.run(app.handle_text(make_update("پیام موفق", USER), context))
        self.assertFalse(app.anon_rate_ok(USER))


class FormRateRefundTests(Base):
    """باگ ۳: خطای ذخیرهٔ ثبت‌نام نباید از سقف ساعتی/روزانهٔ فرم کم کند."""

    def test_failed_registration_is_refunded(self):
        app._form_times.clear()
        ms.set_feature_flag("free_analysis_enabled", True)
        context = make_context()
        context.user_data["waiting_for_free_analysis_details"] = True
        form = "نام و نام خانوادگی: علی رضایی\nشماره تماس: 09121234567\nمقطع: دوازدهم"
        with patch.object(app, "load_db", side_effect=RuntimeError("disk")):
            for _ in range(app.FORM_PER_HOUR + 3):
                asyncio.run(app.handle_text(make_update(form, USER), context))
        self.assertEqual(app._form_times.get(USER), [])
        self.assertTrue(context.user_data.get("waiting_for_free_analysis_details"))


class BroadcastCountTests(Base):
    """باگ ۴: شمارندهٔ مخاطبان باید مثل تأیید نهایی، خود ادمین را کنار بگذارد."""

    def test_audience_view_excludes_the_admin(self):
        db = {"monthly_plan": [{"id": ADMIN, "plan": "استارت"}, {"id": USER, "plan": "استارت"}]}
        with patch.object(app, "load_db", return_value=db):
            app._bc_audience_view(["monthly_plan"], exclude=ADMIN)
            self.assertEqual(app.broadcast.recipients(["monthly_plan"], db, exclude=ADMIN), [USER])
        with patch.object(app, "load_db", return_value=db), \
                patch.object(app.broadcast, "recipients", wraps=app.broadcast.recipients) as spy:
            app._bc_audience_view(["monthly_plan"], exclude=ADMIN)
            self.assertEqual(spy.call_args.kwargs.get("exclude"), ADMIN)


class AdminListTests(Base):
    """باگ ۵ و ۶: نام خالی و صفحهٔ منقضی در فهرست ثبت‌نام‌ها."""

    def _open(self, data, db):
        app.InlineKeyboardButton.reset_mock()
        with patch.object(app, "load_db", return_value=db):
            self.callback(data)
        return [c.args[0] for c in app.InlineKeyboardButton.call_args_list]

    def test_blank_or_non_text_names_get_a_fallback_label(self):
        db = {"monthly_plan": [{"name": "", "id": 1}, {"name": "   ", "id": 2}, {"name": 123, "id": 3},
                               {"id": 4}]}
        labels = self._open("list_monthly_plan_0", db)
        self.assertEqual(labels[:4], ["بدون نام", "بدون نام", "123", "بدون نام"])

    def test_stale_page_shows_the_last_page_instead_of_nothing(self):
        db = {"monthly_plan": [{"name": "علی", "id": 1}]}
        labels = self._open("list_monthly_plan_5", db)
        self.assertEqual(labels, ["علی"])
        self.assertTrue(all("صفحه" not in label for label in labels))


class FullNameTests(unittest.TestCase):
    """باگ ۷: فقط برچسب واقعی نام، نام دانش‌آموز حساب می‌شود."""

    def test_other_name_labels_are_ignored(self):
        form = "نام مدرسه: دبیرستان البرز\nنام پدر: محمد\nنام و نام خانوادگی: علی رضایی\nمقطع: دوازدهم"
        self.assertEqual(extract_full_name(form), "علی رضایی")

    def test_plain_name_label_and_next_line_value(self):
        self.assertEqual(extract_full_name("نام: سارا\nمقطع: دهم"), "سارا")
        self.assertEqual(extract_full_name("نام و نام خانوادگی:\nسارا احمدی\nمقطع: دهم"), "سارا احمدی")

    def test_school_name_alone_is_not_a_student_name(self):
        self.assertEqual(extract_full_name("نام مدرسه: البرز\nمقطع: دهم"), "")


class ExamAnswerParsingTests(test_exam.FlowTests):
    """باگ ۸ و ۹: Infinity در JSON و گزینهٔ خارج از محدوده در حالت تمرین."""

    def test_infinity_answer_does_not_crash_the_endpoints(self):
        h = self.login()
        att = self.c.post("/exam/api/start", headers=h, json={"count": 3, "mode": "practice"}).json["attempt"]
        qid = att["questions"][0]["id"]
        raw = json.dumps({"attempt_id": att["id"], "answers": {qid: 1}}).replace(": 1}", ": Infinity}")
        r = self.c.post("/exam/api/save", headers=h, data=raw, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        raw = json.dumps({"attempt_id": att["id"], "question_id": qid, "choice": 1}).replace('"choice": 1', '"choice": Infinity')
        r = self.c.post("/exam/api/check", headers=h, data=raw, content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_invalid_choice_does_not_lock_the_question(self):
        h = self.login()
        att = self.c.post("/exam/api/start", headers=h, json={"count": 3, "mode": "practice"}).json["attempt"]
        qid = att["questions"][0]["id"]
        for bad in (0, 9, -2):
            r = self.c.post("/exam/api/check", headers=h, json={"attempt_id": att["id"], "question_id": qid, "choice": bad})
            self.assertEqual(r.status_code, 400, bad)
        ok = self.c.post("/exam/api/check", headers=h, json={"attempt_id": att["id"], "question_id": qid, "choice": 2})
        self.assertEqual(ok.json["choice"], 2)


class TakhminLeadTests(unittest.TestCase):
    """باگ ۱۰: اگر گزارش تخمین تراز به گروه نرسید، گم نشود و قول تماس هم داده نشود."""

    def _run(self, failing_chats):
        payload = {"action": "takhmin_nohaei", "field": "tajrobi", "scores": {"farsi": "15"},
                   "phone": "09121234567", "taraz_min": 1, "taraz_max": 2}
        update = MagicMock()
        update.effective_message.web_app_data.data = json.dumps(payload)
        update.effective_message.reply_text = AsyncMock()
        update.effective_user.id = 5
        update.effective_user.full_name = "علی"
        update.effective_user.username = "ali"
        context = MagicMock()
        context.bot_data = {"admin_id": 999}

        async def send(chat_id, **kwargs):
            if chat_id in failing_chats:
                raise RuntimeError("chat not found")

        context.bot.send_message = AsyncMock(side_effect=send)
        with patch.object(takhmin_taraz, "LOG_GROUP_ID", -100):
            asyncio.run(takhmin_taraz.handle_webapp_data(update, context))
        return context, update.effective_message.reply_text.await_args.args[0]

    def test_report_falls_back_to_the_owner(self):
        context, receipt = self._run({-100})
        self.assertEqual([c.kwargs["chat_id"] for c in context.bot.send_message.await_args_list], [-100, 999])
        self.assertIn("مشاوران ما در اسرع وقت", receipt)

    def test_no_callback_promise_when_nobody_got_the_report(self):
        _, receipt = self._run({-100, 999})
        self.assertNotIn("مشاوران ما در اسرع وقت", receipt)
        self.assertIn("ارتباط با پشتیبانی", receipt)


class AnonymousStoreRobustnessTests(unittest.TestCase):
    """باگ ۱۱: یک رکورد خراب نباید کل مسیر پاسخ و ساخت پیام ناشناس را از کار بیندازد."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = anon.STORE_FILE
        anon.STORE_FILE = os.path.join(self.tmp.name, "anon.json")

    def tearDown(self):
        anon.STORE_FILE = self.old
        self.tmp.cleanup()

    def _write(self, messages):
        with open(anon.STORE_FILE, "w", encoding="utf-8") as handle:
            json.dump({"messages": messages, "pending_replies": {}}, handle)

    def test_group_lookup_skips_malformed_records(self):
        self._write({"bad": "garbage", "good": {"group_chat_id": 1, "group_message_id": 2, "status": "sent",
                                                "created_at": 9e12, "user_id": 3}})
        self.assertEqual(anon.find_by_group_message(1, 2), "good")
        self.assertIsNone(anon.find_by_group_message(1, 3))

    def test_unreadable_timestamp_does_not_block_new_messages(self):
        self._write({"old": {"created_at": "abc", "user_id": 1}})
        message_id = anon.create_message(5)
        self.assertEqual(anon.get_message(message_id)["user_id"], 5)
        self.assertIsNone(anon.get_message("old"))


if __name__ == "__main__":
    unittest.main()
