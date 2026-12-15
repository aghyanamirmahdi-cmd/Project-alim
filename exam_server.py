"""اجرای مستقل آزمون آنلاین (بیرون از ربات)، مثلاً روی دامنهٔ جدا:

    gunicorn exam_server:app --workers 1 --threads 8 --bind 0.0.0.0:$PORT

متغیرها: EXAM_DB_FILE، EXAM_SECRET (اجباری در این حالت)، EXAM_ADMIN_PASSWORD (ورود وب به /exam/admin)،
EXAM_ALLOW_GUEST=1، و در صورت تمایل BOT_TOKEN برای پذیرفتن ورود از Mini App تلگرام.
"""
import logging
import os

from flask import Flask, redirect

from exam import init_exam

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
app = Flask(__name__, static_folder=None)
init_exam(app)


@app.get("/")
def home():
    return redirect("/exam")


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5050")))
