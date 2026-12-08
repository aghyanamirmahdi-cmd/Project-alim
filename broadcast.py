"""پیام همگانی: فهرست کاربران، انتخاب مخاطب، ارسال و حذف."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid

from consultation_plans import MONTHLY_PLANS, SESSION_PLANS

logger = logging.getLogger("formulaone")

USERS_FILE = os.getenv("BOT_USERS_FILE", "users.json")
HISTORY_FILE = os.getenv("BROADCAST_FILE", "broadcasts.json")
MAX_ITEMS = 20
HISTORY_LIMIT = 30
SEND_DELAY = 0.05  # ثانیه به ازای هر پیام؛ زیر سقف سرعت تلگرام

AUDIENCES = {
    "all": "همهٔ کاربران",
    "monthly_plan": "همهٔ طرح‌های ماهانه",
    **{f"m_{key}": f"ماهانه: {plan['name']}" for key, plan in MONTHLY_PLANS.items()},
    **{key: plan["name"] for key, plan in SESSION_PLANS.items()},
    "free_analysis": "طرح آنالیز و تماس رایگان",
    "single_session": "طرح تک جلسه قدیمی",
}


def _load(path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data) -> None:
    fd, temp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)
    os.replace(temp, path)


def add_user(user_id: int) -> None:
    data = _load(USERS_FILE)
    if str(user_id) not in data:
        data[str(user_id)] = int(time.time())
        _save(USERS_FILE, data)


def recipients(selected, db: dict, exclude=None) -> list:
    """شناسهٔ یکتای مخاطبان؛ درخواست‌های لغوشده در طرح‌ها حساب نمی‌شوند."""
    found = set()
    everyone = "all" in selected
    if everyone:
        found.update(int(uid) for uid in _load(USERS_FILE) if uid.lstrip("-").isdigit())
    for bucket, rows in db.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), int):
                continue
            match = everyone
            if not match and row.get("followup_status") != "cancelled":
                match = bucket in selected or (bucket == "monthly_plan" and any(
                    f"m_{key}" in selected and row.get("plan") == plan["name"]
                    for key, plan in MONTHLY_PLANS.items()))
            if match:
                found.add(row["id"])
    found.discard(exclude)
    return sorted(found)


def get(broadcast_id: str):
    return _load(HISTORY_FILE).get(broadcast_id)


def history() -> list:
    return sorted(_load(HISTORY_FILE).items(), key=lambda kv: kv[1]["created"], reverse=True)


def create(label: str, total: int) -> str:
    data = _load(HISTORY_FILE)
    for old, _ in history()[HISTORY_LIMIT - 1:]:
        data.pop(old, None)
    broadcast_id = uuid.uuid4().hex[:10]
    data[broadcast_id] = {"created": time.time(), "label": label, "total": total,
                          "status": "sending", "failed": 0, "sent": {}}
    _save(HISTORY_FILE, data)
    return broadcast_id


def update(broadcast_id: str, **fields) -> None:
    data = _load(HISTORY_FILE)
    if broadcast_id in data:
        data[broadcast_id].update(fields)
        _save(HISTORY_FILE, data)


# ارسال‌های در حال اجرا در همین پردازش؛ مقدار True یعنی «متوقف و حذف کن».
running: dict = {}


async def _retry(call):
    """در محدودیت سرعت تلگرام صبر می‌کند و دوباره تلاش می‌کند."""
    for attempt in range(3):
        try:
            return await call()
        except Exception as exc:  # noqa: BLE001
            wait = getattr(exc, "retry_after", None)
            if hasattr(wait, "total_seconds"):
                wait = wait.total_seconds()
            if not isinstance(wait, (int, float)) or attempt == 2:
                raise
            await asyncio.sleep(wait + 1)


async def send(bot, broadcast_id: str, from_chat: int, message_ids: list, targets: list) -> None:
    sent, failed = {}, 0
    ids = sorted(message_ids)  # copy_messages ترتیب صعودی می‌خواهد و آلبوم را حفظ می‌کند
    for number, chat_id in enumerate(targets, 1):
        if running.get(broadcast_id):
            break
        try:
            copies = await _retry(lambda: bot.copy_messages(
                chat_id=chat_id, from_chat_id=from_chat, message_ids=ids))
            sent[str(chat_id)] = [item.message_id for item in copies]
        except Exception as exc:  # noqa: BLE001 - کاربر ربات را مسدود کرده و غیره
            failed += 1
            logger.info(f"[broadcast] delivery failed: {exc}")
        if number % 20 == 0:
            update(broadcast_id, sent=sent, failed=failed)
        await asyncio.sleep(SEND_DELAY * len(ids))
    update(broadcast_id, sent=sent, failed=failed, status="done")


async def delete(bot, broadcast_id: str):
    """حذف از چت گیرنده‌ها؛ (موفق، ناموفق). ناموفق‌ها برای تلاش دوباره می‌مانند."""
    record = get(broadcast_id)
    if not record:
        return 0, 0
    left, done = {}, 0
    for chat_id, ids in record["sent"].items():
        try:
            await _retry(lambda: bot.delete_messages(chat_id=int(chat_id), message_ids=ids))
            done += 1
        except Exception as exc:  # noqa: BLE001
            left[chat_id] = ids
            logger.info(f"[broadcast] delete failed: {exc}")
        await asyncio.sleep(SEND_DELAY)
    update(broadcast_id, sent=left, status="done" if left else "deleted")
    return done, len(left)
