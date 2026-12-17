"""آزمون آنلاین FormulaOne: بانک سؤال دسته‌بندی‌شده (درس، مبحث، منبع، پایه، سطح) + Mini App + پنل مدیریت.

ادغام در اپ Flask ربات:
    from exam import init_exam
    init_exam(app, notify=..., is_admin=...)

اجرای مستقل (بیرون از ربات): gunicorn exam_server:app
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque

from flask import Blueprint, Response, jsonify, render_template, request, send_from_directory

from . import auth, grading, importer, store
from . import taxonomy as tx

logger = logging.getLogger("formulaone.exam")
HERE = os.path.dirname(os.path.abspath(__file__))
bp = Blueprint("exam", __name__, url_prefix="/exam", template_folder="templates", static_folder="static",
               static_url_path="/assets")

_config = {
    "notify": None,          # notify(tg_id: int, text: str, attempt_id: str) -> None
    "is_admin": None,        # is_admin(tg_id: int) -> bool
    "on_result": None,       # on_result(attempt: dict, result: dict) -> None (گزارش به گروه و ...)
    "bot_username": "",
    "allow_guest": None,     # None یعنی از EXAM_ALLOW_GUEST خوانده شود
}
MAX_QUESTIONS = 100
GRACE_SECONDS = 90
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGE_BYTES = 3 * 1024 * 1024


def init_exam(app, *, notify=None, is_admin=None, on_result=None, bot_username: str = "",
              allow_guest_default: bool = True) -> None:
    """allow_guest_default: در ادغام با ربات False است تا قفل عضویت با باز کردن مستقیم سایت دور زده نشود."""
    _config.update(notify=notify, is_admin=is_admin, on_result=on_result,
                   bot_username=(bot_username or os.getenv("EXAM_BOT_USERNAME", "")).lstrip("@"),
                   allow_guest=os.getenv("EXAM_ALLOW_GUEST", "1" if allow_guest_default else "0") == "1")
    if not app.config.get("MAX_CONTENT_LENGTH"):
        app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # جلوگیری از DoS با بدنهٔ بسیار بزرگ
    _ready.clear()
    if "exam" not in app.blueprints:
        app.register_blueprint(bp)


_ready = set()
_ready_lock = threading.Lock()


@bp.before_request
def _before():
    ensure_ready()


def ensure_ready():
    """ساخت جدول‌ها و پر کردن بانک خالی با نمونه‌ها، در اولین استفاده (نه هنگام import)."""
    if _ready:
        return
    with _ready_lock:
        if not _ready:
            store.conn()
            seed_if_empty()
            _ready.add(True)


def set_bot_username(username: str) -> None:
    if username and not _config["bot_username"]:
        _config["bot_username"] = username.lstrip("@")


def seed_if_empty() -> None:
    """بانک خالی با سؤال‌های نمونهٔ تألیفی پر می‌شود تا محصول از روز اول قابل امتحان باشد."""
    if os.getenv("EXAM_SEED_SAMPLES", "1") != "1" or store.stats()["questions"]:
        return
    path = os.path.join(HERE, "sample_questions.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as handle:
            result = store.upsert_questions(json.load(handle))
        logger.info("[exam] seeded %s sample questions", result["added"])


# ------------------------------------------------------------------ helpers
_rate = defaultdict(deque)
_rate_lock = threading.Lock()


def _client_ip() -> str:
    """IP واقعی پشت پراکسی (Render/Cloudflare)؛ فقط برای محدودیت نرخ استفاده می‌شود."""
    fwd = request.headers.get("X-Forwarded-For", "")
    ip = fwd.split(",")[0].strip() if fwd else ""
    return (ip or request.remote_addr or "?")[:64]


def _limited(key: str, limit: int, window: int) -> bool:
    now = time.time()
    with _rate_lock:
        if len(_rate) > 20000:  # جلوگیری از رشد بی‌حد حافظه
            for k in [k for k, q in _rate.items() if not q or q[-1] < now - 3600]:
                del _rate[k]
        q = _rate[key]
        while q and q[0] < now - window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False


def _err(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _allow_guest() -> bool:
    if _config["allow_guest"] is None:
        return os.getenv("EXAM_ALLOW_GUEST", "1") == "1"
    return bool(_config["allow_guest"])


def _bot_token() -> str:
    return os.getenv("BOT_TOKEN", "").strip()


def _admin_ids() -> set:
    ids = set()
    for part in re.split(r"[,\s]+", os.getenv("EXAM_ADMIN_IDS", "") + " " + os.getenv("ADMIN_ID", "")):
        if part.strip().isdigit():
            ids.add(int(part))
    return ids


def _is_admin_tg(tg_id) -> bool:
    if tg_id is None:
        return False
    if _config["is_admin"]:
        try:
            return bool(_config["is_admin"](int(tg_id)))
        except Exception:  # noqa: BLE001
            logger.exception("[exam] is_admin callback failed")
    return int(tg_id) in _admin_ids()


def _session():
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    return auth.read_token(token)


def _user():
    s = _session()
    return s if s and s.get("key") else None


def _admin():
    s = _session()
    if not s or not s.get("admin"):
        return None
    if s.get("tg_id") is not None and not _is_admin_tg(s["tg_id"]):
        return None  # ادمین بعداً حذف شده است
    return s


def _public_q(q: dict) -> dict:
    return {k: q[k] for k in ("id", "subject", "topic", "source", "grade", "difficulty", "year", "text", "options", "image")}


def _attempt_view(a: dict) -> dict:
    qs = store.get_questions(a["question_ids"], with_answer=False)
    return {"id": a["id"], "title": a["title"], "mode": a["mode"], "exam_id": a["exam_id"], "deadline": a["deadline"],
            "started_at": a["started_at"], "server_now": time.time(), "negative": a["negative"],
            "questions": [_public_q(q) for q in qs], "answers": a["answers"], "checked": a["checked"]}


def _mask(name: str) -> str:
    parts = (name or "کاربر").split()
    return parts[0] + (" " + parts[-1][0] + "." if len(parts) > 1 else "")


def _clean_filters(raw: dict) -> dict:
    out = {}
    for name in store.FILTER_FIELDS:
        values = raw.get(name + "s", raw.get(name))
        if isinstance(values, str):
            values = [values]
        if isinstance(values, list):
            vals = [tx.canonical(name, str(v)[:120]) if name not in ("topic", "year") else str(v).strip()[:120]
                    for v in values[:60]]
            vals = [v for v in vals if v][:60]
            if vals:
                out[name] = vals
    return out


def _result_payload(a: dict, *, admin: bool = False) -> dict:
    exam = store.get_exam(a["exam_id"]) if a["exam_id"] else None
    hide = bool(exam and store.exam_is_open(exam) and not admin)
    qs = store.get_questions(a["question_ids"], with_answer=True)
    result = a["result"] or {}
    review = {r["id"]: r for r in result.get("review", [])}
    items = []
    for q in qs:
        r = review.get(q["id"], {})
        items.append({**_public_q(q), "answer": None if hide else q["answer"],
                      "explanation": "" if hide else q["explanation"],
                      "choice": r.get("choice"), "status": "hidden" if hide else r.get("status", "blank")})
    payload = {"id": a["id"], "title": a["title"], "mode": a["mode"], "exam_id": a["exam_id"],
               "started_at": a["started_at"], "submitted_at": a["submitted_at"], "late": a["late"],
               "duration": (a["submitted_at"] or time.time()) - a["started_at"],
               "result": {k: v for k, v in result.items() if k != "review"},
               "level": grading.level_label(result.get("percent", 0)), "items": items, "answers_hidden": hide,
               "answers_open_at": exam["closes_at"] if hide and exam else None,
               "bot_username": _config["bot_username"]}
    if a["exam_id"]:
        board = store.leaderboard(a["exam_id"], limit=0)
        mine = next((b for b in board if b["user_key"] == a["user_key"]), None)
        payload["rank"] = {"rank": mine["rank"] if mine else None, "of": len(board)}
    if admin:
        payload["user_name"] = a["user_name"]
    return payload


CSP = ("default-src 'self'; script-src 'self' https://telegram.org https://cdn.jsdelivr.net; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net; "
       "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net data:; img-src 'self' https: data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors https://web.telegram.org https://*.telegram.org")


@bp.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if resp.mimetype == "text/html":
        resp.headers.setdefault("Content-Security-Policy", CSP)
    if request.path.startswith("/exam/api") or request.path.startswith("/exam/admin"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


# ------------------------------------------------------------------ pages
@bp.get("")
@bp.get("/")
def page():
    return render_template("exam/app.html", allow_guest=_allow_guest())


@bp.get("/admin")
def admin_page():
    return render_template("exam/admin.html", password_login=bool(os.getenv("EXAM_ADMIN_PASSWORD", "").strip()))


@bp.get("/media/<path:name>")
def media(name):
    if os.path.splitext(name.lower())[1] not in IMAGE_TYPES:
        return "Not found", 404
    return send_from_directory(os.path.abspath(os.getenv("EXAM_MEDIA_DIR", "exam_media")), name, max_age=86400)


# ------------------------------------------------------------------ session
@bp.post("/api/session")
def session():
    body = request.get_json(silent=True) or {}
    init_data = str(body.get("initData") or "")
    if init_data:
        user = auth.verify_init_data(init_data, _bot_token())
        if not user:
            return _err("ورود از تلگرام تأیید نشد. Mini App را دوباره از ربات باز کنید.", 401)
        ident = auth.telegram_identity(user)
    elif body.get("token") and (auth.read_token(body["token"]) or {}).get("key"):
        ident = auth.read_token(body["token"])
        ident.pop("exp", None)
        if ident.get("kind") == "guest" and not _allow_guest():
            return _err("این آزمون فقط از داخل ربات تلگرام در دسترس است.", 403)
        if time.time() - float(ident.get("iat") or 0) > auth.SESSION_MAX_AGE:
            return _err("نشست منقضی شده است؛ دوباره وارد شوید.", 401)
    elif _allow_guest():
        if _limited("guest:" + _client_ip(), 30, 3600) or _limited("guest:all", 3000, 3600):
            return _err("تعداد ورود زیاد است؛ کمی بعد دوباره تلاش کنید.", 429)
        try:
            ident = auth.guest_identity(body.get("name"), body.get("guest_id"))
        except ValueError as exc:
            return _err(str(exc))
    else:
        return _err("این آزمون فقط از داخل ربات تلگرام در دسترس است.", 403)
    payload = {k: ident.get(k) for k in ("key", "tg_id", "name", "kind", "guest_id")}
    payload["iat"] = ident.get("iat") or int(time.time())
    token = auth.make_token(payload)
    return jsonify({"ok": True, "token": token, "user": {"name": ident["name"], "kind": ident["kind"],
                                                         "guest_id": ident.get("guest_id")},
                    "is_admin": _is_admin_tg(ident.get("tg_id"))})


@bp.get("/api/meta")
def meta():
    user = _user()
    data = {"ok": True, "taxonomy": tx.meta(), "facets": store.facets(), "bot_username": _config["bot_username"]}
    if user:
        a = store.open_attempt(user["key"])
        data["open_attempt"] = {"id": a["id"], "title": a["title"], "deadline": a["deadline"]} if a else None
    return jsonify(data)


@bp.post("/api/count")
def count():
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": True, "count": store.count_matching(_clean_filters(body.get("filters") or {}))})


# ------------------------------------------------------------------ taking an exam
@bp.post("/api/start")
def start():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    if _limited("start:" + user["key"], 40, 3600):
        return _err("تعداد آزمون‌های ساخته‌شده در این ساعت زیاد است.", 429)
    body = request.get_json(silent=True) or {}
    current = store.open_attempt(user["key"])
    if current and not body.get("discard_open"):
        return jsonify({"ok": True, "resumed": True, "attempt": _attempt_view(current)})
    if current:
        _finalize(current, auto=True)

    exam_id = str(body.get("exam_id") or "")
    if exam_id:
        exam = store.get_exam(exam_id)
        if not exam or not store.exam_is_open(exam):
            return _err("این آزمون در حال حاضر فعال نیست.", 404)
        if _bot_token() and user.get("kind") != "telegram":
            return _err("آزمون‌های آماده و رتبه‌بندی فقط از داخل ربات تلگرام در دسترس‌اند.", 403)
        aid, previous = store.create_exam_attempt_once(
            exam, user_key=user["key"], user_name=user.get("name", ""), tg_id=user.get("tg_id"))
        if previous:
            if previous["submitted_at"]:
                return jsonify({"ok": True, "already": True, "attempt_id": previous["id"]})
            return jsonify({"ok": True, "resumed": True, "attempt": _attempt_view(previous)})
        return jsonify({"ok": True, "attempt": _attempt_view(store.get_attempt(aid))})

    filters = _clean_filters(body.get("filters") or {})
    try:
        n = max(3, min(MAX_QUESTIONS, int(body.get("count", 20))))
        minutes = int(body.get("minutes", 0))
    except (TypeError, ValueError):
        return _err("تعداد یا زمان نامعتبر است.")
    mode = "practice" if body.get("mode") == "practice" else "exam"
    if mode == "exam":
        minutes = max(1, min(300, minutes or round(n * 1.2)))
    else:
        minutes = max(0, min(300, minutes))
    avoid = store.seen_question_ids(user["key"]) if body.get("only_new") else None
    ids = store.pick_questions(filters, n, avoid_ids=avoid, exclude_ids=_open_exam_question_ids())
    if not ids:
        return _err("با این فیلترها سؤالی پیدا نشد. فیلترها را کمتر کنید.", 404)
    title = " ".join(str(body.get("title") or "").split())[:80] or " · ".join(filters.get("subject", [])[:3]) or "آزمون ترکیبی"
    aid = store.create_attempt(user_key=user["key"], user_name=user.get("name", ""), tg_id=user.get("tg_id"),
                               mode=mode, question_ids=ids, minutes=minutes, negative=bool(body.get("negative", True)),
                               title=title, filters=filters)
    return jsonify({"ok": True, "attempt": _attempt_view(store.get_attempt(aid)), "short": len(ids) < n})


@bp.get("/api/open")
def open_current():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    a = store.open_attempt(user["key"])
    return jsonify({"ok": True, "attempt": _attempt_view(a) if a else None})


def _open_exam_question_ids() -> set:
    """سؤال‌های آزمون‌های آمادهٔ باز تا پایان آزمون در آزمون دلخواه و تمرین نمی‌آیند (لو نرفتن پاسخ)."""
    ids = set()
    for e in store.list_exams():
        if store.exam_is_open(e):
            ids.update(e["question_ids"])
    return ids


def _owned_attempt(aid: str, user: dict):
    a = store.get_attempt(aid)
    if not a or a["user_key"] != user["key"]:
        return None
    return a


def _clean_answers(a: dict, raw) -> dict:
    allowed = set(a["question_ids"])
    out = {}
    if isinstance(raw, dict):
        for qid, choice in raw.items():
            if qid in allowed:
                try:
                    c = int(choice)
                except (TypeError, ValueError, OverflowError):  # JSON پایتون «Infinity» را هم می‌پذیرد
                    continue
                if 1 <= c <= 6:
                    out[qid] = c
    return out


@bp.post("/api/save")
def save():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    body = request.get_json(silent=True) or {}
    a = _owned_attempt(str(body.get("attempt_id")), user)
    if not a or a["submitted_at"]:
        return _err("آزمون پیدا نشد یا به پایان رسیده است.", 404)
    if a["deadline"] and time.time() > a["deadline"] + GRACE_SECONDS:
        return _err("زمان آزمون تمام شده است.", 409)
    answers = _clean_answers(a, body.get("answers"))
    for qid in a["checked"]:  # پاسخ سؤالِ بررسی‌شده در حالت تمرین قفل است
        if qid in a["answers"]:
            answers[qid] = a["answers"][qid]
    store.save_answers(a["id"], answers)
    return jsonify({"ok": True})


@bp.post("/api/check")
def check():
    """حالت تمرین: پاسخ یک سؤال بلافاصله بررسی و قفل می‌شود."""
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    body = request.get_json(silent=True) or {}
    a = _owned_attempt(str(body.get("attempt_id")), user)
    qid = str(body.get("question_id"))
    if not a or a["submitted_at"] or a["mode"] != "practice" or qid not in a["question_ids"]:
        return _err("این سؤال قابل بررسی نیست.", 404)
    q = store.get_questions([qid], with_answer=True)
    if not q:
        return _err("سؤال پیدا نشد.", 404)
    q = q[0]
    answers, checked = dict(a["answers"]), dict(a["checked"])
    if qid not in checked:
        try:
            choice = int(body.get("choice"))
        except (TypeError, ValueError, OverflowError):
            return _err("یک گزینه انتخاب کنید.")
        if not 1 <= choice <= len(q.get("options") or ()):
            # گزینهٔ نامعتبر نباید سؤال را قفل کند (پاسخِ قفل‌شده دیگر عوض نمی‌شود).
            return _err("گزینهٔ انتخاب‌شده معتبر نیست.")
        answers[qid] = choice
        checked[qid] = {"answer": q["answer"], "explanation": q["explanation"]}
        store.save_answers(a["id"], answers, checked)
    return jsonify({"ok": True, "answer": q["answer"], "explanation": q["explanation"], "choice": answers.get(qid)})


def _finalize(a: dict, answers: dict | None = None, *, auto: bool = False):
    answers = a["answers"] if answers is None else answers
    qs = store.get_questions(a["question_ids"], with_answer=True)
    result = grading.grade(qs, answers, negative=a["negative"])
    late = bool(a["deadline"] and time.time() > a["deadline"] + GRACE_SECONDS)
    if not store.finish_attempt(a["id"], answers, result, late):
        return None
    a = store.get_attempt(a["id"])
    _after_result(a, result, auto=auto)
    return a


def _after_result(a: dict, result: dict, *, auto: bool) -> None:
    if a["tg_id"] and _config["notify"]:
        weak = "، ".join(w["label"].split(" › ")[-1] for w in result.get("weak_topics", [])[:3])
        text = (f"📝 نتیجهٔ آزمون «{a['title']}»" + (" (پایان خودکار)" if auto else "") + "\n\n"
                f"درصد: {result['percent']}٪ — {grading.level_label(result['percent'])}\n"
                f"✅ درست: {result['correct']}   ❌ غلط: {result['wrong']}   ⚪️ نزده: {result['blank']}\n")
        if weak:
            text += f"\n📌 مباحثی که باید بیشتر تمرین کنی: {weak}\n"
            text += "برای برنامهٔ رفع این ضعف‌ها، از «طرح های مشاوره 🎯» با مشاوران ما در ارتباط باش."
        try:
            _config["notify"](int(a["tg_id"]), text, a["id"])
        except Exception:  # noqa: BLE001
            logger.exception("[exam] notify failed")
    if _config["on_result"]:
        try:
            _config["on_result"](a, result)
        except Exception:  # noqa: BLE001
            logger.exception("[exam] on_result failed")


@bp.post("/api/submit")
def submit():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    body = request.get_json(silent=True) or {}
    a = _owned_attempt(str(body.get("attempt_id")), user)
    if not a:
        return _err("آزمون پیدا نشد.", 404)
    if not a["submitted_at"]:
        answers = _clean_answers(a, body.get("answers"))
        if a["deadline"] and time.time() > a["deadline"] + GRACE_SECONDS:
            answers = a["answers"]  # پاسخ‌های پس از پایان زمان پذیرفته نمی‌شوند؛ آخرین ذخیره ملاک است
        for qid in a["checked"]:
            if qid in a["answers"]:
                answers[qid] = a["answers"][qid]
        _finalize(a, answers)
    a = store.get_attempt(a["id"])
    return jsonify({"ok": True, "result": _result_payload(a)})


@bp.post("/api/abandon")
def abandon():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    body = request.get_json(silent=True) or {}
    a = _owned_attempt(str(body.get("attempt_id")), user)
    if a and not a["submitted_at"]:
        _finalize(a, auto=True)
    return jsonify({"ok": True})


@bp.get("/api/result/<aid>")
def result(aid):
    user, admin = _user(), _admin()
    a = store.get_attempt(aid)
    if not a or not ((user and a["user_key"] == user["key"]) or admin):
        return _err("کارنامه پیدا نشد.", 404)
    if not a["submitted_at"]:
        if a["deadline"] and time.time() > a["deadline"] + GRACE_SECONDS:
            a = _finalize(a, auto=True) or store.get_attempt(aid)
        else:
            return _err("این آزمون هنوز تمام نشده است.", 409)
    return jsonify({"ok": True, "result": _result_payload(a, admin=bool(admin))})


@bp.get("/api/history")
def history():
    user = _user()
    if not user:
        return _err("ابتدا وارد شوید.", 401)
    attempts = [a for a in store.user_attempts(user["key"], 60) if a["submitted_at"]]
    items = [{"id": a["id"], "title": a["title"], "mode": a["mode"], "submitted_at": a["submitted_at"],
              "percent": (a["result"] or {}).get("percent", 0), "total": (a["result"] or {}).get("total", 0),
              "correct": (a["result"] or {}).get("correct", 0)} for a in attempts]
    topics = grading.merge_history([a["result"] for a in attempts])
    return jsonify({"ok": True, "attempts": items, "topics": topics})


@bp.get("/api/exams")
def exams():
    user = _user()
    out = []
    for e in store.list_exams():
        if e["closes_at"] and e["closes_at"] < time.time() - 30 * 86400:
            continue
        item = {k: e[k] for k in ("id", "title", "description", "question_count", "minutes", "negative", "opens_at",
                                  "closes_at", "tags", "one_attempt")}
        item["open"] = store.exam_is_open(e)
        if user:
            mine = store.exam_attempt_of(user["key"], e["id"])
            item["my_attempt"] = ({"id": mine["id"], "done": bool(mine["submitted_at"]),
                                   "percent": (mine["result"] or {}).get("percent")} if mine else None)
        out.append(item)
    return jsonify({"ok": True, "exams": out, "server_now": time.time()})


@bp.get("/api/leaderboard/<eid>")
def board(eid):
    e = store.get_exam(eid)
    if not e:
        return _err("آزمون پیدا نشد.", 404)
    user = _user()
    full = store.leaderboard(eid, limit=0)
    mine = next((b for b in full if user and b["user_key"] == user["key"]), None)
    clean = lambda b: {"rank": b["rank"], "name": _mask(b["name"]), "percent": b["percent"],
                       "duration": round(b["duration"]), "me": bool(user and b["user_key"] == user["key"])}
    return jsonify({"ok": True, "title": e["title"], "top": [clean(b) for b in full[:20]],
                    "me": clean(mine) if mine else None, "participants": len(full)})


# ------------------------------------------------------------------ admin
@bp.post("/admin/api/login")
def admin_login():
    body = request.get_json(silent=True) or {}
    ident = None
    if body.get("initData"):
        user = auth.verify_init_data(str(body["initData"]), _bot_token())
        if user and _is_admin_tg(user["id"]):
            ident = {"tg_id": user["id"], "name": auth.telegram_identity(user)["name"]}
    elif body.get("link"):
        data = auth.read_token(str(body["link"]))
        if data and data.get("admin_link") and _is_admin_tg(data.get("tg_id")):
            if not store.consume_nonce(str(data.get("n", ""))):
                return _err("این لینک قبلاً استفاده شده است؛ از ربات لینک تازه بگیرید.", 403)
            ident = {"tg_id": data["tg_id"], "name": data.get("name", "ادمین")}
    elif body.get("password"):
        expected = os.getenv("EXAM_ADMIN_PASSWORD", "").strip()
        if _limited("adminpw:" + _client_ip(), 8, 900) or _limited("adminpw:all", 60, 900):
            return _err("تلاش زیاد؛ ۱۵ دقیقه بعد دوباره امتحان کنید.", 429)
        if expected and secrets.compare_digest(str(body["password"]), expected):
            ident = {"tg_id": None, "name": "ادمین وب"}
    if not ident:
        return _err("دسترسی مدیریت تأیید نشد.", 403)
    token = auth.make_token({"admin": True, **ident}, ttl=12 * 3600)
    return jsonify({"ok": True, "token": token, "name": ident["name"]})


def admin_link_token(tg_id: int, name: str = "") -> str:
    """توکن یک‌بارمصرف ۱۵ دقیقه‌ای ورود به پنل از لینک ربات (برای مرورگر بیرون از تلگرام)."""
    return auth.make_token({"admin_link": True, "tg_id": int(tg_id), "name": name[:60], "n": secrets.token_hex(12)},
                           ttl=15 * 60)


def _require_admin():
    a = _admin()
    return a


@bp.get("/admin/api/questions")
def admin_questions():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    filters = {k: request.args.getlist(k) for k in store.FILTER_FIELDS if request.args.getlist(k)}
    filters["q"] = request.args.get("q", "")
    page = max(0, int(request.args.get("page", 0) or 0))
    items, total = store.list_questions(filters, limit=30, offset=page * 30)
    return jsonify({"ok": True, "items": items, "total": total, "page": page})


@bp.post("/admin/api/questions")
def admin_save_question():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    body = request.get_json(silent=True) or {}
    result = store.upsert_questions([body])
    if result["errors"]:
        return _err(result["errors"][0][1])
    return jsonify({"ok": True, **result})


@bp.post("/admin/api/questions/<qid>/toggle")
def admin_toggle_question(qid):
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": store.set_question_active(qid, bool(body.get("active")))})


@bp.delete("/admin/api/questions/<qid>")
def admin_delete_question(qid):
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    return jsonify({"ok": store.delete_question(qid)})


@bp.post("/admin/api/import")
def admin_import():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    f = request.files.get("file")
    if not f:
        return _err("فایلی ارسال نشد.")
    data = f.read(15 * 1024 * 1024 + 1)
    if len(data) > 15 * 1024 * 1024:
        return _err("فایل بزرگ‌تر از ۱۵ مگابایت است.")
    try:
        rows = importer.parse_file(f.filename or "", data)
    except ValueError as exc:
        return _err(str(exc))
    if not rows:
        return _err("هیچ ردیفی در فایل پیدا نشد.")
    defaults = {k: request.form.get(k, "").strip() for k in ("subject", "source", "grade", "field", "difficulty", "year")}
    for row in rows:
        for k, v in defaults.items():
            if v and not row.get(k):
                row[k] = v
    result = store.upsert_questions(rows)
    errors = [{"row": r + 1, "error": e} for r, e in result["errors"][:50]]  # +1 برای ردیف سرستون
    return jsonify({"ok": True, "added": result["added"], "updated": result["updated"], "errors": errors,
                    "error_count": len(result["errors"])})


@bp.post("/admin/api/media")
def admin_media():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    f = request.files.get("file")
    ext = os.path.splitext((f.filename or "").lower())[1] if f else ""
    if not f or ext not in IMAGE_TYPES:
        return _err("فقط تصویر png، jpg، webp یا gif.")
    data = f.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        return _err("حجم تصویر حداکثر ۳ مگابایت است.")
    folder = os.path.abspath(os.getenv("EXAM_MEDIA_DIR", "exam_media"))
    os.makedirs(folder, exist_ok=True)
    name = uuid.uuid4().hex[:16] + ext
    with open(os.path.join(folder, name), "wb") as handle:
        handle.write(data)
    return jsonify({"ok": True, "url": f"/exam/media/{name}"})


@bp.get("/admin/api/exams")
def admin_exams():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    items = []
    for e in store.list_exams(include_inactive=True):
        board = store.leaderboard(e["id"], limit=0)
        e = {k: v for k, v in e.items() if k != "question_ids"}
        e["participants"] = len(board)
        e["average"] = round(sum(b["percent"] for b in board) / len(board), 1) if board else None
        items.append(e)
    return jsonify({"ok": True, "items": items})


@bp.post("/admin/api/exams")
def admin_create_exam():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    body = request.get_json(silent=True) or {}
    filters = _clean_filters(body.get("filters") or {})
    ids = body.get("question_ids")
    try:
        if not isinstance(ids, list) or not ids:
            n = max(3, min(MAX_QUESTIONS, int(body.get("count", 20))))
            ids = store.pick_questions(filters, n)
        eid = store.create_exam(title=body.get("title"), question_ids=[str(i) for i in ids],
                                minutes=int(body.get("minutes") or 30), description=body.get("description", ""),
                                negative=bool(body.get("negative", True)), one_attempt=bool(body.get("one_attempt", True)),
                                opens_at=float(body.get("opens_at") or 0), closes_at=float(body.get("closes_at") or 0),
                                tags=filters)
    except (TypeError, ValueError) as exc:
        return _err(str(exc) or "اطلاعات آزمون نامعتبر است.")
    return jsonify({"ok": True, "id": eid, "question_count": len(ids)})


@bp.post("/admin/api/exams/<eid>/toggle")
def admin_toggle_exam(eid):
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": store.set_exam_active(eid, bool(body.get("active")))})


@bp.delete("/admin/api/exams/<eid>")
def admin_delete_exam(eid):
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    return jsonify({"ok": store.delete_exam(eid)})


def analytics() -> dict:
    attempts = store.all_finished_attempts()
    topic = defaultdict(lambda: {"total": 0, "correct": 0, "wrong": 0, "blank": 0})
    source = defaultdict(lambda: {"total": 0, "correct": 0, "wrong": 0, "blank": 0})
    per_q = defaultdict(lambda: [0, 0])
    for a in attempts:
        res = a["result"] or {}
        for b in res.get("by", {}).get("topic", []):
            for k in ("total", "correct", "wrong", "blank"):
                topic[b["label"]][k] += b.get(k, 0)
        for b in res.get("by", {}).get("source", []):
            for k in ("total", "correct", "wrong", "blank"):
                source[b["label"]][k] += b.get(k, 0)
        for r in res.get("review", []):
            per_q[r["id"]][0] += 1
            per_q[r["id"]][1] += r["status"] == "correct"
    pct = lambda b: grading.percent(b["correct"], b["wrong"], b["total"], True)
    hard_ids = [qid for qid, (n, c) in sorted(per_q.items(), key=lambda kv: kv[1][1] / kv[1][0]) if n >= 3][:10]
    hard_q = {q["id"]: q for q in store.get_questions(hard_ids, with_answer=True)}
    return {
        "stats": store.stats(),
        "topics": sorted(({"label": k, **v, "percent": pct(v)} for k, v in topic.items()), key=lambda b: b["percent"])[:25],
        "sources": sorted(({"label": k, **v, "percent": pct(v)} for k, v in source.items()), key=lambda b: -b["total"]),
        "hardest": [{"id": qid, "text": hard_q[qid]["text"][:160], "subject": hard_q[qid]["subject"],
                     "topic": hard_q[qid]["topic"], "attempts": per_q[qid][0],
                     "correct_rate": round(100 * per_q[qid][1] / per_q[qid][0])} for qid in hard_ids if qid in hard_q],
        "recent": [{"id": a["id"], "name": a["user_name"], "title": a["title"], "percent": (a["result"] or {}).get("percent"),
                    "submitted_at": a["submitted_at"], "telegram": bool(a["tg_id"])} for a in attempts[:30]],
    }


@bp.get("/admin/api/stats")
def admin_stats():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    return jsonify({"ok": True, **analytics()})


def _cell(v):
    """جلوگیری از تزریق فرمول در اکسل (=، +، -، @ در ابتدای خانه)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _csv_response(rows: list[list], filename: str) -> Response:
    buf = io.StringIO()
    csv.writer(buf).writerows([[_cell(c) for c in r] for r in rows])
    return Response(("\ufeff" + buf.getvalue()).encode("utf-8"), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@bp.get("/admin/export/attempts.csv")
def export_attempts():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    rows = [["نام", "آیدی تلگرام", "آزمون", "حالت", "درصد", "درست", "غلط", "نزده", "مباحث ضعیف", "زمان پایان"]]
    for a in store.all_finished_attempts(20000):
        r = a["result"] or {}
        rows.append([a["user_name"], a["tg_id"] or "", a["title"], "تمرین" if a["mode"] == "practice" else "آزمون",
                     r.get("percent"), r.get("correct"), r.get("wrong"), r.get("blank"),
                     "، ".join(w["label"] for w in r.get("weak_topics", [])),
                     time.strftime("%Y-%m-%d %H:%M", time.gmtime((a["submitted_at"] or 0) + 12600))])
    return _csv_response(rows, "exam_attempts.csv")


@bp.get("/admin/export/questions.csv")
def export_questions():
    if not _require_admin():
        return _err("دسترسی ندارید.", 403)
    rows = [importer.TEMPLATE_COLUMNS + ["فعال", "شناسه"]]
    offset = 0
    while True:
        items, total = store.list_questions({}, limit=500, offset=offset)
        for q in items:
            opts = (q["options"] + ["", "", "", ""])[:4]
            rows.append([q["subject"], q["topic"], q["source"], q["grade"], q["field"], q["difficulty"], q["year"],
                         q["text"], *opts, q["answer"], q["explanation"], q["image"], 1 if q["active"] else 0, q["id"]])
        offset += 500
        if offset >= total:
            break
    return _csv_response(rows, "exam_questions.csv")


@bp.get("/admin/template.csv")
def template():
    return Response(importer.template_csv(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=exam_template.csv"})
