"""تست‌های آزمون آنلاین (بانک سؤال، ورود، اجرای آزمون، تصحیح، پنل مدیریت، بک‌آپ)."""
import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from flask import Flask  # noqa: E402

import exam  # noqa: E402
from exam import auth, grading, importer, store  # noqa: E402
from exam import taxonomy as tx  # noqa: E402

TOKEN = "123456:TEST-token"


def init_data(user_id=777, name="سارا", age=0, token=TOKEN):
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "AAE",
              "user": json.dumps({"id": user_id, "first_name": name}, ensure_ascii=False)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def make_q(i, subject="ریاضی", topic="مشتق", source="کنکور سراسری", answer=1, **kw):
    return dict({"id": f"q{i}", "subject": subject, "topic": topic, "source": source, "grade": "دوازدهم",
                 "difficulty": "متوسط", "text": f"سؤال {i}", "options": ["الف", "ب", "ج", "د"], "answer": answer,
                 "explanation": f"توضیح {i}"}, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"EXAM_DB_FILE": os.path.join(self.tmp.name, "exam.db"), "BOT_TOKEN": TOKEN,
                                           "EXAM_SEED_SAMPLES": "0", "ADMIN_ID": "999", "EXAM_ADMIN_PASSWORD": "pw-123",
                                           "EXAM_MEDIA_DIR": os.path.join(self.tmp.name, "media")})
        self.env.start()
        store.reset_for_tests()
        exam._rate.clear()
        self.sent = []
        app = Flask(__name__)
        exam.bp_registered = False
        exam.init_exam(app, notify=lambda tg, text, aid: self.sent.append((tg, text, aid)))
        self.c = app.test_client()

    def tearDown(self):
        store.reset_for_tests()
        self.env.stop()
        self.tmp.cleanup()

    def login(self, **body):
        r = self.c.post("/exam/api/session", json=body or {"name": "علی رضایی"})
        self.assertEqual(r.status_code, 200, r.json)
        return {"Authorization": "Bearer " + r.json["token"]}

    def admin(self):
        r = self.c.post("/exam/admin/api/login", json={"password": "pw-123"})
        return {"Authorization": "Bearer " + r.json["token"]}


class AuthTests(Base):
    def test_init_data_valid_tampered_expired(self):
        self.assertEqual(auth.verify_init_data(init_data(), TOKEN)["id"], 777)
        self.assertIsNone(auth.verify_init_data(init_data().replace("777", "778"), TOKEN))
        self.assertIsNone(auth.verify_init_data(init_data(age=90000), TOKEN))
        self.assertIsNone(auth.verify_init_data(init_data(token="other:tok"), TOKEN))

    def test_session_from_telegram_and_guest(self):
        r = self.c.post("/exam/api/session", json={"initData": init_data()})
        self.assertEqual(r.json["user"]["kind"], "telegram")
        r = self.c.post("/exam/api/session", json={"initData": init_data() + "x"})
        self.assertEqual(r.status_code, 401)
        r = self.c.post("/exam/api/session", json={"name": "x"})
        self.assertEqual(r.status_code, 400)
        with patch.dict(exam._config, {"allow_guest": False}):
            self.assertEqual(self.c.post("/exam/api/session", json={"name": "علی"}).status_code, 403)

    def test_forged_token_rejected(self):
        h = self.login()
        bad = h["Authorization"][:-3] + "abc"
        self.assertEqual(self.c.get("/exam/api/history", headers={"Authorization": bad}).status_code, 401)


class FlowTests(Base):
    def setUp(self):
        super().setUp()
        store.upsert_questions([make_q(i, answer=(i % 4) + 1) for i in range(10)] +
                               [make_q(100 + i, subject="زیست‌شناسی", topic="ژنتیک", source="قلمچی") for i in range(5)])

    def test_taxonomy_aliases(self):
        self.assertEqual(tx.canonical("source", "قلمچی"), "قلم‌چی")
        self.assertEqual(tx.canonical("source", "Gaj"), "گاج")
        self.assertEqual(tx.canonical("grade", "۱۲"), "دوازدهم")
        self.assertEqual(store.facets()["source"]["قلم‌چی"], 5)

    def test_filters_and_answers_hidden(self):
        h = self.login()
        r = self.c.post("/exam/api/start", headers=h, json={"filters": {"subject": ["زیست‌شناسی"]}, "count": 20})
        att = r.json["attempt"]
        self.assertEqual(len(att["questions"]), 5)
        self.assertTrue(r.json["short"])
        self.assertTrue(all(q["subject"] == "زیست‌شناسی" for q in att["questions"]))
        self.assertNotIn("answer", json.dumps(att["questions"]))
        self.assertNotIn("explanation", json.dumps(att["questions"]))

    def test_exam_grading_with_negative_marks_and_notify(self):
        h = self.login(initData=init_data())
        att = self.c.post("/exam/api/start", headers=h, json={"filters": {"subject": "ریاضی"}, "count": 10}).json["attempt"]
        truth = {q.id if hasattr(q, "id") else q["id"]: q["answer"] for q in store.get_questions(
            [x["id"] for x in att["questions"]], with_answer=True)}
        ids = list(truth)
        answers = {ids[i]: truth[ids[i]] for i in range(6)}                      # ۶ درست
        answers.update({ids[i]: truth[ids[i]] % 4 + 1 for i in range(6, 9)})    # ۳ غلط، ۱ نزده
        res = self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": answers}).json["result"]
        self.assertEqual((res["result"]["correct"], res["result"]["wrong"], res["result"]["blank"]), (6, 3, 1))
        self.assertEqual(res["result"]["percent"], round((18 - 3) / 30 * 100, 1))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], 777)
        again = self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": {}}).json["result"]
        self.assertEqual(again["result"]["correct"], 6)  # تحویل دوباره نتیجه را عوض نمی‌کند
        self.assertEqual(len(self.sent), 1)

    def test_other_user_cannot_read_or_submit(self):
        h1, h2 = self.login(name="علی رضایی"), self.login(name="مریم احمدی")
        att = self.c.post("/exam/api/start", headers=h1, json={"count": 5}).json["attempt"]
        self.assertEqual(self.c.post("/exam/api/submit", headers=h2, json={"attempt_id": att["id"]}).status_code, 404)
        self.c.post("/exam/api/submit", headers=h1, json={"attempt_id": att["id"]})
        self.assertEqual(self.c.get(f"/exam/api/result/{att['id']}", headers=h2).status_code, 404)
        self.assertEqual(self.c.get(f"/exam/api/result/{att['id']}", headers=self.admin()).status_code, 200)

    def test_resume_and_deadline(self):
        h = self.login()
        att = self.c.post("/exam/api/start", headers=h, json={"count": 5, "minutes": 1}).json["attempt"]
        qid = att["questions"][0]["id"]
        self.c.post("/exam/api/save", headers=h, json={"attempt_id": att["id"], "answers": {qid: 2, "bogus": 1}})
        r = self.c.post("/exam/api/start", headers=h, json={"count": 5})
        self.assertTrue(r.json["resumed"])
        self.assertEqual(r.json["attempt"]["answers"], {qid: 2})
        self.assertEqual(self.c.get("/exam/api/open", headers=h).json["attempt"]["id"], att["id"])
        a = store.get_attempt(att["id"])
        with patch("time.time", return_value=a["deadline"] + 500):
            self.assertEqual(self.c.post("/exam/api/save", headers=h, json={"attempt_id": att["id"], "answers": {qid: 3}}).status_code, 409)
            res = self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": {qid: 3}}).json["result"]
        self.assertEqual(next(i for i in res["items"] if i["id"] == qid)["choice"], 2)  # پاسخ پس از مهلت پذیرفته نشد
        self.assertTrue(res["late"])

    def test_practice_check_locks_answer(self):
        h = self.login()
        att = self.c.post("/exam/api/start", headers=h, json={"count": 3, "mode": "practice"}).json["attempt"]
        qid = att["questions"][0]["id"]
        r = self.c.post("/exam/api/check", headers=h, json={"attempt_id": att["id"], "question_id": qid, "choice": 1}).json
        self.assertIn("explanation", r)
        r2 = self.c.post("/exam/api/check", headers=h, json={"attempt_id": att["id"], "question_id": qid, "choice": 2}).json
        self.assertEqual(r2["choice"], 1)
        res = self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": {qid: 2}}).json["result"]
        self.assertEqual(next(i for i in res["items"] if i["id"] == qid)["choice"], 1)

    def test_ready_exam_one_attempt_leaderboard(self):
        adm = self.admin()
        r = self.c.post("/exam/admin/api/exams", headers=adm, json={"title": "جمع‌بندی ریاضی", "filters": {"subject": ["ریاضی"]},
                                                                    "count": 4, "minutes": 10})
        eid = r.json["id"]
        guest = self.login(name="مهمان")
        self.assertEqual(self.c.post("/exam/api/start", headers=guest, json={"exam_id": eid}).status_code, 403)
        scores = []
        for uid_, name, right in ((501, "علی رضایی", 4), (502, "مریم احمدی", 2)):
            h = self.login(initData=init_data(user_id=uid_, name=name))
            att = self.c.post("/exam/api/start", headers=h, json={"exam_id": eid}).json["attempt"]
            truth = {q["id"]: q["answer"] for q in store.get_questions([x["id"] for x in att["questions"]], with_answer=True)}
            ans = {k: v for k, v in list(truth.items())[:right]}
            res = self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": ans}).json["result"]
            self.assertTrue(res["answers_hidden"])                      # آزمون هنوز باز است: کلید لو نمی‌رود
            self.assertTrue(all(i["answer"] is None and not i["explanation"] for i in res["items"]))
            scores.append(res)
            again = self.c.post("/exam/api/start", headers=h, json={"exam_id": eid}).json
            self.assertTrue(again["already"])
        # سؤال‌های آزمون باز در آزمون دلخواه نمی‌آیند
        custom = self.c.post("/exam/api/start", headers=guest, json={"filters": {"subject": ["ریاضی"]}, "count": 20}).json
        self.assertFalse(set(q["id"] for q in custom["attempt"]["questions"]) & set(store.get_exam(eid)["question_ids"]))
        board = self.c.get(f"/exam/api/leaderboard/{eid}", headers=h).json
        self.assertEqual([b["percent"] for b in board["top"]], [100.0, 50.0])
        store.set_exam_active(eid, False)  # پس از بسته شدن، پاسخ‌نامه دیده می‌شود
        aid = scores[1]["id"]
        self.assertFalse(self.c.get(f"/exam/api/result/{aid}", headers=h).json["result"]["answers_hidden"])
        store.set_exam_active(eid, True)
        self.assertEqual(board["top"][1]["name"], "مریم ا.")
        self.assertTrue(board["me"]["me"])
        exams = self.c.get("/exam/api/exams", headers=h).json["exams"]
        self.assertTrue(exams[0]["my_attempt"]["done"])

    def test_history_aggregates_topics(self):
        h = self.login()
        for _ in range(2):
            att = self.c.post("/exam/api/start", headers=h, json={"count": 5, "filters": {"subject": "زیست"}}).json["attempt"]
            self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"], "answers": {}})
        hist = self.c.get("/exam/api/history", headers=h).json
        self.assertEqual(len(hist["attempts"]), 2)
        self.assertEqual(hist["topics"][0]["total"], 10)


class AdminTests(Base):
    def test_admin_auth_paths(self):
        self.assertEqual(self.c.get("/exam/admin/api/stats").status_code, 403)
        self.assertEqual(self.c.post("/exam/admin/api/login", json={"password": "wrong"}).status_code, 403)
        self.assertEqual(self.c.post("/exam/admin/api/login", json={"initData": init_data(user_id=5)}).status_code, 403)
        ok = self.c.post("/exam/admin/api/login", json={"initData": init_data(user_id=999)})
        self.assertEqual(ok.status_code, 200)
        link = exam.admin_link_token(999, "مالک")
        self.assertEqual(self.c.post("/exam/admin/api/login", json={"link": link}).status_code, 200)
        user = self.login()
        self.assertEqual(self.c.get("/exam/admin/api/stats", headers=user).status_code, 403)

    def test_import_csv_persian_headers_and_errors(self):
        rows = [importer.TEMPLATE_COLUMNS,
                ["زیست", "ژنتیک", "قلمچی", "۱۲", "تجربی", "سخت", "1402", "متن", "a", "b", "c", "d", "۳", "چون…", ""],
                ["", "", "", "", "", "", "", "بدون درس", "a", "b", "c", "d", "1", "", ""],
                ["شیمی", "", "گاج", "", "", "", "", "پاسخ بد", "a", "b", "", "", "4", "", ""]]
        buf = io.StringIO()
        import csv
        csv.writer(buf).writerows(rows)
        data = {"file": (io.BytesIO(buf.getvalue().encode("utf-8")), "bank.csv"), "year": "1403"}
        r = self.c.post("/exam/admin/api/import", headers=self.admin(), data=data, content_type="multipart/form-data").json
        self.assertEqual((r["added"], r["error_count"]), (1, 2))
        q = store.list_questions({})[0][0]
        self.assertEqual((q["subject"], q["source"], q["grade"], q["difficulty"], q["answer"], q["year"]),
                         ("زیست‌شناسی", "قلم‌چی", "دوازدهم", "سخت", 3, "1402"))

    def test_import_xlsx(self):
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["درس", "مبحث", "منبع", "متن سؤال", "گزینه ۱", "گزینه ۲", "گزینه ۳", "گزینه ۴", "پاسخ"])
        ws.append(["فیزیک", "نور", "ماز", "سؤال نور", "1", "2", "3", "4", 2])
        out = io.BytesIO()
        wb.save(out)
        data = {"file": (io.BytesIO(out.getvalue()), "bank.xlsx")}
        r = self.c.post("/exam/admin/api/import", headers=self.admin(), data=data, content_type="multipart/form-data").json
        self.assertEqual(r["added"], 1)
        self.assertEqual(store.facets()["source"], {"ماز": 1})

    def test_question_crud_stats_exports(self):
        adm = self.admin()
        r = self.c.post("/exam/admin/api/questions", headers=adm, json={"subject": "ریاضی", "text": "؟", "option1": "1",
                                                                       "option2": "2", "answer": "2"})
        self.assertTrue(r.json["ok"])
        qid = store.list_questions({})[0][0]["id"]
        self.c.post(f"/exam/admin/api/questions/{qid}/toggle", headers=adm, json={"active": False})
        self.assertEqual(store.facets()["total"], 0)
        self.assertIn("ریاضی", self.c.get("/exam/admin/export/questions.csv", headers=adm).data.decode("utf-8"))
        self.assertEqual(self.c.get("/exam/admin/export/attempts.csv").status_code, 403)
        self.assertTrue(self.c.get("/exam/admin/api/stats", headers=adm).json["ok"])
        self.c.delete(f"/exam/admin/api/questions/{qid}", headers=adm)
        self.assertEqual(store.stats()["questions"], 0)

    def test_media_upload_only_images(self):
        adm = self.admin()
        bad = self.c.post("/exam/admin/api/media", headers=adm, data={"file": (io.BytesIO(b"x"), "a.html")},
                          content_type="multipart/form-data")
        self.assertEqual(bad.status_code, 400)
        ok = self.c.post("/exam/admin/api/media", headers=adm, data={"file": (io.BytesIO(b"\x89PNG"), "a.png")},
                         content_type="multipart/form-data").json
        self.assertEqual(self.c.get(ok["url"]).status_code, 200)
        self.assertEqual(self.c.get("/exam/media/../exam.db").status_code, 404)


class StoreTests(Base):
    def test_validation(self):
        for bad, msg in (({"subject": "ریاضی", "text": "", "options": ["a", "b"], "answer": 1}, "متن"),
                         ({"subject": "ریاضی", "text": "x", "options": ["a"], "answer": 1}, "گزینه"),
                         ({"subject": "ریاضی", "text": "x", "options": ["a", "b"], "answer": 3}, "محدوده"),
                         ({"subject": "ریاضی", "text": "x", "options": ["a", "b"], "answer": 1, "image": "javascript:x"}, "تصویر")):
            with self.assertRaises(ValueError) as cm:
                store.validate_question(bad)
            self.assertIn(msg, str(cm.exception))

    def test_snapshot_roundtrip_merges(self):
        store.upsert_questions([make_q(1), make_q(2)])
        snap = json.loads(json.dumps(store.snapshot()))
        store.reset_for_tests()
        with patch.dict(os.environ, {"EXAM_DB_FILE": os.path.join(self.tmp.name, "other.db")}):
            store.upsert_questions([make_q(3)])
            counts = store.restore_snapshot(snap)
            self.assertEqual(counts["questions"], 2)
            self.assertEqual(store.stats()["questions"], 3)
            self.assertEqual(store.restore_snapshot(snap)["questions"], 0)
        store.reset_for_tests()

    def test_seed_samples_valid(self):
        with open(os.path.join(os.path.dirname(exam.__file__), "sample_questions.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(store.upsert_questions(data)["errors"], [])

    def test_grading_percent(self):
        self.assertEqual(grading.percent(10, 0, 10, True), 100.0)
        self.assertEqual(grading.percent(0, 3, 3, True), -33.3)
        self.assertEqual(grading.percent(1, 3, 4, True), 0.0)


class SecurityTests(Base):
    def test_admin_link_is_single_use(self):
        link = exam.admin_link_token(999, "مالک")
        self.assertEqual(self.c.post("/exam/admin/api/login", json={"link": link}).status_code, 200)
        self.assertEqual(self.c.post("/exam/admin/api/login", json={"link": link}).status_code, 403)

    def test_question_id_cannot_carry_markup(self):
        with self.assertRaises(ValueError):
            store.validate_question({"id": '"><img src=x onerror=alert(1)>', "subject": "ریاضی", "text": "x",
                                     "options": ["a", "b"], "answer": 1})

    def test_csv_export_neutralizes_formulas(self):
        h = self.login(name="=HYPERLINK(\"http://evil\")")
        store.upsert_questions([make_q(1)])
        att = self.c.post("/exam/api/start", headers=h, json={"count": 3}).json["attempt"]
        self.c.post("/exam/api/submit", headers=h, json={"attempt_id": att["id"]})
        body = self.c.get("/exam/admin/export/attempts.csv", headers=self.admin()).data.decode("utf-8")
        self.assertIn("'=HYPERLINK", body)

    def test_restore_rejects_tampered_rows(self):
        counts = store.restore_snapshot({
            "questions": [dict(make_q(5), options='["a","b"]', image="javascript:alert(1)", active=1, created_at=1,
                               updated_at=1, field="", year=""),
                          dict(make_q(6), options="not json", active=1, created_at=1, updated_at=1)],
            "attempts": [{"id": "x", "user_key": "tg:1 OR 1", "mode": "exam", "question_ids": "[]", "started_at": 1}]})
        self.assertEqual(counts["rejected"], 3)
        self.assertEqual(store.stats()["questions"], 0)

    def test_query_token_not_accepted(self):
        token = self.admin()["Authorization"][7:]
        self.assertEqual(self.c.get("/exam/admin/export/attempts.csv?t=" + token).status_code, 403)

    def test_guest_key_not_raw_guest_id(self):
        r = self.c.post("/exam/api/session", json={"name": "علی رضایی"}).json
        self.assertNotIn(r["user"]["guest_id"], auth.read_token(r["token"])["key"])

    def test_guest_rate_limit_is_per_client_ip(self):
        for i in range(30):
            r = self.c.post("/exam/api/session", json={"name": "کاربر الف"}, headers={"X-Forwarded-For": "1.1.1.1"})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c.post("/exam/api/session", json={"name": "کاربر الف"},
                                     headers={"X-Forwarded-For": "1.1.1.1"}).status_code, 429)
        self.assertEqual(self.c.post("/exam/api/session", json={"name": "کاربر ب"},
                                     headers={"X-Forwarded-For": "2.2.2.2"}).status_code, 200)

    def test_body_size_limited(self):
        r = self.c.post("/exam/api/count", data=b"{" + b" " * (17 * 1024 * 1024) + b"}", content_type="application/json")
        self.assertEqual(r.status_code, 413)

    def test_security_headers(self):
        r = self.c.get("/exam")
        self.assertIn("frame-ancestors", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.c.get("/exam/api/meta").headers["Cache-Control"], "no-store")


class PageTests(Base):
    def test_pages_render(self):
        self.assertIn("آزمون آنلاین", self.c.get("/exam").data.decode())
        self.assertIn("مدیریت آزمون", self.c.get("/exam/admin").data.decode())
        self.assertEqual(self.c.get("/exam/assets/app.js").status_code, 200)


if __name__ == "__main__":
    unittest.main()
