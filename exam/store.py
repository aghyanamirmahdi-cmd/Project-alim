"""بانک سؤال و آزمون آنلاین FormulaOne — لایهٔ ذخیره‌سازی (SQLite، امن برای چند نخ).

همهٔ داده‌ها در یک فایل SQLite (EXAM_DB_FILE، پیش‌فرض exam.db) نگه داشته می‌شوند. برای میزبان‌های
با دیسک موقت، snapshot()/restore_snapshot() نسخهٔ JSON سؤال‌ها، آزمون‌ها و آخرین شرکت‌ها را
می‌سازند تا همراه بک‌آپ دیتابیس ربات در تلگرام پین شوند.
"""
from __future__ import annotations

import json
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from typing import Any, Iterable

from . import taxonomy as tx

_LOCK = threading.RLock()
_CONN: sqlite3.Connection | None = None
_CONN_PATH = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    grade TEXT NOT NULL DEFAULT '',
    field TEXT NOT NULL DEFAULT '',
    difficulty TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    options TEXT NOT NULL,
    answer INTEGER NOT NULL,
    explanation TEXT NOT NULL DEFAULT '',
    image TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS q_subject ON questions(subject, topic);
CREATE TABLE IF NOT EXISTS exams (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    question_ids TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    negative INTEGER NOT NULL DEFAULT 1,
    one_attempt INTEGER NOT NULL DEFAULT 1,
    opens_at REAL NOT NULL DEFAULT 0,
    closes_at REAL NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    tags TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY,
    user_key TEXT NOT NULL,
    user_name TEXT NOT NULL DEFAULT '',
    tg_id INTEGER,
    exam_id TEXT,
    mode TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    filters TEXT NOT NULL DEFAULT '{}',
    question_ids TEXT NOT NULL,
    answers TEXT NOT NULL DEFAULT '{}',
    checked TEXT NOT NULL DEFAULT '{}',
    negative INTEGER NOT NULL DEFAULT 1,
    started_at REAL NOT NULL,
    deadline REAL NOT NULL DEFAULT 0,
    submitted_at REAL,
    late INTEGER NOT NULL DEFAULT 0,
    result TEXT
);
CREATE INDEX IF NOT EXISTS a_user ON attempts(user_key, started_at);
CREATE INDEX IF NOT EXISTS a_exam ON attempts(exam_id);
CREATE TABLE IF NOT EXISTS used_links (
    nonce TEXT PRIMARY KEY,
    used_at REAL NOT NULL
);
"""


def db_path() -> str:
    return os.getenv("EXAM_DB_FILE", "exam.db")


def conn() -> sqlite3.Connection:
    global _CONN, _CONN_PATH
    with _LOCK:
        path = db_path()
        if _CONN is None or _CONN_PATH != path:
            if _CONN is not None:
                _CONN.close()
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
            _CONN = sqlite3.connect(path, check_same_thread=False, timeout=30, isolation_level=None)
            _CONN.row_factory = sqlite3.Row
            _CONN.execute("PRAGMA journal_mode=WAL")
            _CONN.execute("PRAGMA busy_timeout=30000")
            _CONN.executescript(SCHEMA)
            _CONN_PATH = path
        return _CONN


def _q(sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
    with _LOCK:
        return conn().execute(sql, tuple(args)).fetchall()


def _x(sql: str, args: Iterable = ()) -> int:
    with _LOCK:
        return conn().execute(sql, tuple(args)).rowcount


def reset_for_tests() -> None:
    global _CONN, _CONN_PATH
    with _LOCK:
        if _CONN is not None:
            _CONN.close()
        _CONN, _CONN_PATH = None, None


# ------------------------------------------------------------------ questions
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAFE_IMAGE = re.compile(r"(https://[^\s\"'<>]+|/exam/media/[A-Za-z0-9_.-]+)")


def safe_image(value) -> str:
    value = str(value or "").strip()
    return value if _SAFE_IMAGE.fullmatch(value) else ""


def validate_question(raw: dict) -> dict:
    """Normalize one question; raises ValueError (Persian message) when unusable."""
    if not isinstance(raw, dict):
        raise ValueError("سؤال باید یک شیء باشد")
    text = str(raw.get("text") or "").strip()
    if not text:
        raise ValueError("متن سؤال خالی است")
    options = raw.get("options")
    if not isinstance(options, list):
        options = [raw.get(f"option{i}") for i in range(1, 7)]
    options = [str(o).strip() for o in options if o is not None and str(o).strip()]
    if not 2 <= len(options) <= 6:
        raise ValueError("سؤال باید بین ۲ تا ۶ گزینه داشته باشد")
    try:
        answer = int(tx.to_ascii_digits(str(raw.get("answer", "")).strip()))
    except ValueError:
        raise ValueError("شمارهٔ گزینهٔ درست عدد نیست") from None
    if not 1 <= answer <= len(options):
        raise ValueError("شمارهٔ گزینهٔ درست خارج از محدوده است")
    subject = tx.canonical("subject", raw.get("subject"))
    if not subject:
        raise ValueError("درس مشخص نشده است")
    image = str(raw.get("image") or "").strip()
    if image and not safe_image(image):
        raise ValueError("آدرس تصویر باید با https:// شروع شود")
    qid = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12]
    if not _ID_RE.fullmatch(qid):
        raise ValueError("شناسهٔ سؤال فقط می‌تواند حرف لاتین، عدد، - و _ باشد (حداکثر ۶۴)")
    return {
        "id": qid,
        "subject": subject,
        "topic": str(raw.get("topic") or "").strip()[:120],
        "source": tx.canonical("source", raw.get("source")) or "تألیفی",
        "grade": tx.canonical("grade", raw.get("grade")),
        "field": tx.canonical("field", raw.get("field")),
        "difficulty": tx.canonical("difficulty", raw.get("difficulty")) or "متوسط",
        "year": tx.to_ascii_digits(str(raw.get("year") or "").strip())[:10],
        "text": text[:6000],
        "options": options,
        "answer": answer,
        "explanation": str(raw.get("explanation") or "").strip()[:6000],
        "image": image,
        "active": 0 if str(raw.get("active", "1")).strip() in ("0", "false", "False", "خیر") else 1,
    }


def upsert_questions(items: list[dict]) -> dict:
    """Insert or update validated questions; returns {'added', 'updated', 'errors': [(row, msg)]}."""
    added = updated = 0
    errors = []
    now = time.time()
    clean = []
    for index, raw in enumerate(items, 1):
        try:
            clean.append(validate_question(raw))
        except ValueError as exc:
            errors.append((index, str(exc)))
    with _LOCK:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            for q in clean:
                exists = c.execute("SELECT 1 FROM questions WHERE id=?", (q["id"],)).fetchone()
                values = (q["subject"], q["topic"], q["source"], q["grade"], q["field"], q["difficulty"], q["year"],
                          q["text"], json.dumps(q["options"], ensure_ascii=False), q["answer"], q["explanation"],
                          q["image"], q["active"])
                if exists:
                    c.execute("""UPDATE questions SET subject=?, topic=?, source=?, grade=?, field=?, difficulty=?, year=?,
                                 text=?, options=?, answer=?, explanation=?, image=?, active=?, updated_at=? WHERE id=?""",
                              values + (now, q["id"]))
                    updated += 1
                else:
                    c.execute("""INSERT INTO questions (subject, topic, source, grade, field, difficulty, year, text, options,
                                 answer, explanation, image, active, created_at, updated_at, id)
                                 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values + (now, now, q["id"]))
                    added += 1
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return {"added": added, "updated": updated, "errors": errors}


def _row_q(row: sqlite3.Row, *, with_answer: bool) -> dict:
    data = {k: row[k] for k in ("id", "subject", "topic", "source", "grade", "field", "difficulty", "year", "text",
                                "image")}
    data["options"] = json.loads(row["options"])
    data["image"] = safe_image(data["image"])
    if with_answer:
        data["answer"] = row["answer"]
        data["explanation"] = row["explanation"]
        data["active"] = bool(row["active"])
    return data


FILTER_FIELDS = ("subject", "topic", "source", "grade", "field", "difficulty", "year")


def _where(filters: dict, *, only_active: bool = True) -> tuple[str, list]:
    clauses, args = [], []
    if only_active:
        clauses.append("active=1")
    for name in FILTER_FIELDS:
        values = filters.get(name) or filters.get(name + "s")
        if isinstance(values, str):
            values = [values]
        if values:
            values = [str(v) for v in values if str(v).strip()][:60]
            if values:
                clauses.append(f"{name} IN ({','.join('?' * len(values))})")
                args += values
    text = str(filters.get("q") or "").strip()
    if text:
        clauses.append("(text LIKE ? OR topic LIKE ?)")
        args += [f"%{text}%", f"%{text}%"]
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def list_questions(filters: dict, *, limit: int = 50, offset: int = 0, only_active: bool = False) -> tuple[list, int]:
    where, args = _where(filters, only_active=only_active)
    total = _q(f"SELECT COUNT(*) n FROM questions{where}", args)[0]["n"]
    rows = _q(f"SELECT * FROM questions{where} ORDER BY updated_at DESC LIMIT ? OFFSET ?", args + [limit, offset])
    return [_row_q(r, with_answer=True) for r in rows], total


def get_questions(ids: list[str], *, with_answer: bool) -> list[dict]:
    if not ids:
        return []
    rows = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for r in _q(f"SELECT * FROM questions WHERE id IN ({','.join('?' * len(part))})", part):
            rows[r["id"]] = r
    return [_row_q(rows[i], with_answer=with_answer) for i in ids if i in rows]


def set_question_active(qid: str, active: bool) -> bool:
    return _x("UPDATE questions SET active=?, updated_at=? WHERE id=?", (1 if active else 0, time.time(), qid)) > 0


def delete_question(qid: str) -> bool:
    return _x("DELETE FROM questions WHERE id=?", (qid,)) > 0


def facets(filters: dict | None = None) -> dict:
    """Counts of active questions per value of each category (for building filter UIs)."""
    out = {}
    for name in FILTER_FIELDS:
        rows = _q(f"SELECT {name} v, COUNT(*) n FROM questions WHERE active=1 GROUP BY {name}")
        out[name] = {r["v"]: r["n"] for r in rows if r["v"]}
    topics = {}
    for r in _q("SELECT subject, topic, COUNT(*) n FROM questions WHERE active=1 AND topic<>'' GROUP BY subject, topic"):
        topics.setdefault(r["subject"], {})[r["topic"]] = r["n"]
    out["topics_by_subject"] = topics
    out["total"] = _q("SELECT COUNT(*) n FROM questions WHERE active=1")[0]["n"]
    return out


def count_matching(filters: dict) -> int:
    where, args = _where(filters)
    return _q(f"SELECT COUNT(*) n FROM questions{where}", args)[0]["n"]


def pick_questions(filters: dict, count: int, *, avoid_ids: set | None = None, rng: random.Random | None = None,
                   exclude_ids: set | None = None) -> list[str]:
    """Random questions matching the filters, preferring ones the user has not seen; grouped by subject."""
    rng = rng or random.SystemRandom()
    where, args = _where(filters)
    rows = [r for r in _q(f"SELECT id, subject FROM questions{where}", args) if not exclude_ids or r["id"] not in exclude_ids]
    fresh = [r for r in rows if not avoid_ids or r["id"] not in avoid_ids]
    seen = [r for r in rows if avoid_ids and r["id"] in avoid_ids]
    rng.shuffle(fresh)
    rng.shuffle(seen)
    chosen = (fresh + seen)[:count]
    order = {s: n for n, s in enumerate(tx.SUBJECT_ORDER)}
    chosen.sort(key=lambda r: order.get(r["subject"], 99))
    return [r["id"] for r in chosen]


def consume_nonce(nonce: str) -> bool:
    """True only the first time a one-time link nonce is used."""
    with _LOCK:
        c = conn()
        c.execute("DELETE FROM used_links WHERE used_at < ?", (time.time() - 3 * 86400,))
        try:
            c.execute("INSERT INTO used_links (nonce, used_at) VALUES (?, ?)", (str(nonce)[:64], time.time()))
            return True
        except sqlite3.IntegrityError:
            return False


# ------------------------------------------------------------------ ready exams
def create_exam(*, title: str, question_ids: list[str], minutes: int, description: str = "", negative: bool = True,
                one_attempt: bool = True, opens_at: float = 0, closes_at: float = 0, tags: dict | None = None) -> str:
    title = str(title or "").strip()
    if not title:
        raise ValueError("عنوان آزمون خالی است")
    if not question_ids:
        raise ValueError("هیچ سؤالی برای این آزمون پیدا نشد")
    minutes = int(minutes)
    if not 1 <= minutes <= 600:
        raise ValueError("زمان آزمون باید بین ۱ تا ۶۰۰ دقیقه باشد")
    eid = uuid.uuid4().hex[:10]
    _x("""INSERT INTO exams (id, title, description, question_ids, minutes, negative, one_attempt, opens_at, closes_at,
          active, tags, created_at) VALUES (?,?,?,?,?,?,?,?,?,1,?,?)""",
       (eid, title[:150], str(description or "")[:1000], json.dumps(question_ids), minutes, 1 if negative else 0,
        1 if one_attempt else 0, float(opens_at or 0), float(closes_at or 0), json.dumps(tags or {}, ensure_ascii=False),
        time.time()))
    return eid


def _row_exam(r: sqlite3.Row) -> dict:
    ids = json.loads(r["question_ids"])
    return {"id": r["id"], "title": r["title"], "description": r["description"], "question_count": len(ids),
            "question_ids": ids, "minutes": r["minutes"], "negative": bool(r["negative"]),
            "one_attempt": bool(r["one_attempt"]), "opens_at": r["opens_at"], "closes_at": r["closes_at"],
            "active": bool(r["active"]), "tags": json.loads(r["tags"] or "{}"), "created_at": r["created_at"]}


def list_exams(*, include_inactive: bool = False) -> list[dict]:
    rows = _q("SELECT * FROM exams" + ("" if include_inactive else " WHERE active=1") + " ORDER BY created_at DESC")
    return [_row_exam(r) for r in rows]


def get_exam(eid: str) -> dict | None:
    rows = _q("SELECT * FROM exams WHERE id=?", (eid,))
    return _row_exam(rows[0]) if rows else None


def set_exam_active(eid: str, active: bool) -> bool:
    return _x("UPDATE exams SET active=? WHERE id=?", (1 if active else 0, eid)) > 0


def delete_exam(eid: str) -> bool:
    return _x("DELETE FROM exams WHERE id=?", (eid,)) > 0


def exam_is_open(exam: dict, now: float | None = None) -> bool:
    now = now or time.time()
    return exam["active"] and (not exam["opens_at"] or now >= exam["opens_at"]) and (
        not exam["closes_at"] or now <= exam["closes_at"])


# ------------------------------------------------------------------ attempts
def create_attempt(*, user_key: str, user_name: str, tg_id: int | None, mode: str, question_ids: list[str],
                   minutes: int, negative: bool, exam_id: str | None = None, title: str = "",
                   filters: dict | None = None) -> str:
    aid = uuid.uuid4().hex
    now = time.time()
    deadline = now + minutes * 60 if minutes else 0
    _x("""INSERT INTO attempts (id, user_key, user_name, tg_id, exam_id, mode, title, filters, question_ids, negative,
          started_at, deadline) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
       (aid, user_key, user_name[:80], tg_id, exam_id, mode, title[:150], json.dumps(filters or {}, ensure_ascii=False),
        json.dumps(question_ids), 1 if negative else 0, now, deadline))
    return aid


def create_exam_attempt_once(exam: dict, *, user_key: str, user_name: str, tg_id) -> tuple:
    """(attempt_id, None) for a new attempt, or (None, existing) — atomic, so parallel starts cannot double up."""
    with _LOCK:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT * FROM attempts WHERE user_key=? AND exam_id=? ORDER BY started_at DESC LIMIT 1",
                            (user_key, exam["id"])).fetchone()
            existing = _row_attempt(row) if row else None
            if existing and (existing["submitted_at"] is None or exam["one_attempt"]):
                if existing["submitted_at"] is None and existing["deadline"] and existing["deadline"] + 90 < time.time():
                    pass  # منقضی‌شده؛ پایین‌تر بررسی می‌شود
                else:
                    c.execute("COMMIT")
                    return None, existing
            aid = uuid.uuid4().hex
            now = time.time()
            c.execute("""INSERT INTO attempts (id, user_key, user_name, tg_id, exam_id, mode, title, filters, question_ids,
                         negative, started_at, deadline) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (aid, user_key, user_name[:80], tg_id, exam["id"], "exam", exam["title"][:150], "{}",
                       json.dumps(exam["question_ids"]), 1 if exam["negative"] else 0, now, now + exam["minutes"] * 60))
            c.execute("COMMIT")
            return aid, None
        except Exception:
            c.execute("ROLLBACK")
            raise


def _row_attempt(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "user_key": r["user_key"], "user_name": r["user_name"], "tg_id": r["tg_id"],
            "exam_id": r["exam_id"], "mode": r["mode"], "title": r["title"], "filters": json.loads(r["filters"] or "{}"),
            "question_ids": json.loads(r["question_ids"]), "answers": json.loads(r["answers"] or "{}"),
            "checked": json.loads(r["checked"] or "{}"), "negative": bool(r["negative"]),
            "started_at": r["started_at"], "deadline": r["deadline"], "submitted_at": r["submitted_at"],
            "late": bool(r["late"]), "result": json.loads(r["result"]) if r["result"] else None}


def get_attempt(aid: str) -> dict | None:
    rows = _q("SELECT * FROM attempts WHERE id=?", (aid,))
    return _row_attempt(rows[0]) if rows else None


def save_answers(aid: str, answers: dict, checked: dict | None = None) -> None:
    if checked is None:
        _x("UPDATE attempts SET answers=? WHERE id=? AND submitted_at IS NULL", (json.dumps(answers), aid))
    else:
        _x("UPDATE attempts SET answers=?, checked=? WHERE id=? AND submitted_at IS NULL",
           (json.dumps(answers), json.dumps(checked), aid))


def finish_attempt(aid: str, answers: dict, result: dict, late: bool) -> bool:
    """Atomically mark the attempt submitted; False if it was already submitted (double submit)."""
    return _x("""UPDATE attempts SET answers=?, result=?, submitted_at=?, late=? WHERE id=? AND submitted_at IS NULL""",
              (json.dumps(answers), json.dumps(result, ensure_ascii=False), time.time(), 1 if late else 0, aid)) > 0


def user_attempts(user_key: str, limit: int = 50) -> list[dict]:
    rows = _q("SELECT * FROM attempts WHERE user_key=? ORDER BY started_at DESC LIMIT ?", (user_key, limit))
    return [_row_attempt(r) for r in rows]


def open_attempt(user_key: str) -> dict | None:
    """Unfinished attempt still within its time (for resuming after closing the Mini App)."""
    now = time.time()
    for a in user_attempts(user_key, 10):
        if a["submitted_at"] is None and (not a["deadline"] or a["deadline"] + 30 > now):
            return a
    return None


def seen_question_ids(user_key: str) -> set:
    seen = set()
    for a in user_attempts(user_key, 200):
        if a["submitted_at"]:
            seen.update(a["question_ids"])
    return seen


def exam_attempt_of(user_key: str, exam_id: str) -> dict | None:
    rows = _q("SELECT * FROM attempts WHERE user_key=? AND exam_id=? ORDER BY started_at DESC LIMIT 1",
              (user_key, exam_id))
    return _row_attempt(rows[0]) if rows else None


def leaderboard(exam_id: str, limit: int = 20) -> list[dict]:
    rows = _q("SELECT * FROM attempts WHERE exam_id=? AND submitted_at IS NOT NULL", (exam_id,))
    best = {}
    for r in rows:
        a = _row_attempt(r)
        res = a["result"] or {}
        key = a["user_key"]
        item = {"name": a["user_name"] or "کاربر", "percent": res.get("percent", 0),
                "duration": (a["submitted_at"] or 0) - a["started_at"], "user_key": key}
        if key not in best or (item["percent"], -item["duration"]) > (best[key]["percent"], -best[key]["duration"]):
            best[key] = item
    ranked = sorted(best.values(), key=lambda i: (-i["percent"], i["duration"]))
    for n, item in enumerate(ranked, 1):
        item["rank"] = n
    return ranked[:limit] if limit else ranked


def all_finished_attempts(limit: int = 5000) -> list[dict]:
    rows = _q("SELECT * FROM attempts WHERE submitted_at IS NOT NULL ORDER BY submitted_at DESC LIMIT ?", (limit,))
    return [_row_attempt(r) for r in rows]


def stats() -> dict:
    total_q = _q("SELECT COUNT(*) n FROM questions")[0]["n"]
    active_q = _q("SELECT COUNT(*) n FROM questions WHERE active=1")[0]["n"]
    finished = _q("SELECT COUNT(*) n, COUNT(DISTINCT user_key) u FROM attempts WHERE submitted_at IS NOT NULL")[0]
    day = _q("SELECT COUNT(*) n FROM attempts WHERE submitted_at > ?", (time.time() - 86400,))[0]["n"]
    return {"questions": total_q, "active_questions": active_q, "attempts": finished["n"], "users": finished["u"],
            "attempts_24h": day, "exams": _q("SELECT COUNT(*) n FROM exams WHERE active=1")[0]["n"]}


# ------------------------------------------------------------------ backup
SNAPSHOT_ATTEMPTS = 3000


def snapshot() -> dict:
    """JSON-friendly copy of the bank (all questions and exams, latest finished attempts)."""
    if _CONN is None and not os.path.exists(db_path()):
        return {"version": 1, "questions": [], "exams": [], "attempts": []}
    with _LOCK:
        qs = [dict(r) for r in _q("SELECT * FROM questions")]
        ex = [dict(r) for r in _q("SELECT * FROM exams")]
        at = [dict(r) for r in _q("SELECT * FROM attempts WHERE submitted_at IS NOT NULL ORDER BY submitted_at DESC LIMIT ?",
                                  (SNAPSHOT_ATTEMPTS,))]
    return {"version": 1, "questions": qs, "exams": ex, "attempts": at}


def _valid_snapshot_row(table: str, row: dict) -> bool:
    try:
        if table == "questions":
            q = validate_question(dict(row, options=json.loads(row.get("options") or "[]")))
            row.update(options=json.dumps(q["options"], ensure_ascii=False), image=q["image"], subject=q["subject"])
            return isinstance(row.get("created_at"), (int, float)) and isinstance(row.get("updated_at"), (int, float))
        if table == "exams":
            ids = json.loads(row.get("question_ids") or "[]")
            return isinstance(ids, list) and all(isinstance(i, str) and _ID_RE.fullmatch(i) for i in ids) and bool(row.get("title"))
        if table == "attempts":
            if not re.fullmatch(r"(tg:\d{1,20}|guest:[0-9a-f]{32})", str(row.get("user_key", ""))):
                return False
            for k in ("question_ids", "answers", "filters", "checked"):
                json.loads(row.get(k) or "{}")
            res = json.loads(row["result"]) if row.get("result") else None
            return res is None or (isinstance(res, dict) and isinstance(res.get("percent", 0), (int, float)))
    except (ValueError, TypeError, KeyError):
        return False
    return False


def restore_snapshot(data: dict) -> dict:
    """Merge a snapshot: rows missing locally are inserted, newer question edits win. Nothing is deleted."""
    if not isinstance(data, dict):
        raise ValueError("snapshot must be an object")
    counts = {"questions": 0, "exams": 0, "attempts": 0}
    with _LOCK:
        c = conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            for table, key in (("questions", "updated_at"), ("exams", None), ("attempts", None)):
                cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
                for row in data.get(table) or []:
                    if not isinstance(row, dict) or not _ID_RE.fullmatch(str(row.get("id", ""))):
                        continue
                    row = {k: row.get(k) for k in cols if k in row}
                    if not _valid_snapshot_row(table, row):
                        counts.setdefault("rejected", 0)
                        counts["rejected"] += 1
                        continue
                    current = c.execute(f"SELECT * FROM {table} WHERE id=?", (row["id"],)).fetchone()
                    if current is not None and not (key and (row.get(key) or 0) > (current[key] or 0)):
                        continue
                    names = list(row)
                    c.execute(f"INSERT OR REPLACE INTO {table} ({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                              [row[n] for n in names])
                    counts[table] += 1
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return counts
