"""Persistent, private routing for anonymous-message replies."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import uuid
from typing import Any

STORE_FILE = os.getenv("ANONYMOUS_MESSAGES_FILE", "anonymous_messages.json")
_LOCK = threading.RLock()


def _empty() -> dict[str, Any]:
    return {"messages": {}, "pending_replies": {}}


def _load_unlocked() -> dict[str, Any]:
    if not os.path.exists(STORE_FILE):
        return _empty()
    try:
        with open(STORE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _empty()
        messages = data.get("messages", {})
        pending = data.get("pending_replies", {})
        if not isinstance(messages, dict) or not isinstance(pending, dict):
            return _empty()
        return {"messages": messages, "pending_replies": pending}
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        # فایل خراب کنار گذاشته می‌شود تا ذخیرهٔ بعدی آن را برای همیشه پاک نکند.
        corrupt = f"{STORE_FILE}.corrupt-{int(time.time())}"
        try:
            os.replace(STORE_FILE, corrupt)
            logging.getLogger("formulaone").error(f"[anonymous] {STORE_FILE} was unreadable ({exc}); kept as {corrupt}")
        except OSError:
            pass
        return _empty()


def _save_unlocked(data: dict[str, Any]) -> None:
    directory = os.path.dirname(os.path.abspath(STORE_FILE))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".anonymous-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, STORE_FILE)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


RETENTION_SECONDS = 30 * 86400  # ارتباط پیام با فرستنده بیش از این نگه داشته نمی‌شود


def _purge_old_unlocked(data: dict[str, Any]) -> None:
    cutoff = time.time() - RETENTION_SECONDS
    def _created(record) -> float:
        try:
            return float(record.get("created_at") or 0)
        except (TypeError, ValueError):
            return 0.0  # تاریخ ناخوانا: رکورد خراب است و پاک می‌شود، نه اینکه ساخت هر پیام تازه خطا بدهد

    old = [k for k, v in data["messages"].items()
           if not isinstance(v, dict) or _created(v) < cutoff]
    for k in old:
        data["messages"].pop(k, None)
    if old:
        gone = set(old)
        data["pending_replies"] = {a: m for a, m in data["pending_replies"].items() if m not in gone}


def create_message(user_id: int) -> str:
    message_id = uuid.uuid4().hex
    with _LOCK:
        data = _load_unlocked()
        _purge_old_unlocked(data)
        data["messages"][message_id] = {
            "user_id": int(user_id),
            "created_at": int(time.time()),
            "status": "created",
            "group_chat_id": None,
            "group_message_id": None,
        }
        _save_unlocked(data)
    return message_id


def get_message(message_id: str) -> dict[str, Any] | None:
    with _LOCK:
        record = _load_unlocked()["messages"].get(message_id)
        return dict(record) if isinstance(record, dict) else None


def update_delivery(message_id: str, chat_id: int, group_message_id: int) -> bool:
    with _LOCK:
        data = _load_unlocked()
        record = data["messages"].get(message_id)
        if not isinstance(record, dict):
            return False
        record.update(status="sent", group_chat_id=int(chat_id), group_message_id=int(group_message_id))
        _save_unlocked(data)
        return True


def delete_message(message_id: str) -> None:
    with _LOCK:
        data = _load_unlocked()
        data["messages"].pop(message_id, None)
        _save_unlocked(data)


def set_pending_reply(admin_id: int, message_id: str) -> bool:
    with _LOCK:
        data = _load_unlocked()
        record = data["messages"].get(message_id)
        if not isinstance(record, dict) or record.get("status") != "sent":
            return False
        key = str(int(admin_id))
        # قفل: تا وقتی ادمین دیگری در حال پاسخ است، کسی نمی‌تواند همین پیام را بگیرد.
        if any(other != key and value == message_id for other, value in data["pending_replies"].items()):
            return False
        data["pending_replies"][key] = message_id
        _save_unlocked(data)
        return True


def reply_holder(message_id: str) -> int | None:
    """Id of the admin currently answering this message, if any."""
    with _LOCK:
        for admin_id, value in _load_unlocked()["pending_replies"].items():
            if value == message_id:
                return int(admin_id)
        return None


def get_pending_reply(admin_id: int) -> str | None:
    with _LOCK:
        value = _load_unlocked()["pending_replies"].get(str(int(admin_id)))
        return value if isinstance(value, str) else None


def clear_pending_reply(admin_id: int) -> None:
    with _LOCK:
        data = _load_unlocked()
        data["pending_replies"].pop(str(int(admin_id)), None)
        _save_unlocked(data)


def complete_reply(admin_id: int, message_id: str) -> dict[str, Any] | None:
    """Consume only the matching pending target and return its private destination."""
    with _LOCK:
        data = _load_unlocked()
        admin_key = str(int(admin_id))
        if data["pending_replies"].get(admin_key) != message_id:
            return None
        record = data["messages"].get(message_id)
        data["pending_replies"].pop(admin_key, None)
        if not isinstance(record, dict):
            _save_unlocked(data)
            return None
        record["status"] = "replied"
        _save_unlocked(data)
        return dict(record)


def restore_pending_reply(admin_id: int, message_id: str) -> bool:
    """Restore a target after Telegram rejected delivery, without changing its owner."""
    with _LOCK:
        data = _load_unlocked()
        record = data["messages"].get(message_id)
        if not isinstance(record, dict) or record.get("status") != "replied":
            return False  # مثلاً فرستنده در همین فاصله پیامش را حذف کرده است
        record["status"] = "sent"
        data["pending_replies"][str(int(admin_id))] = message_id
        _save_unlocked(data)
        return True


def update_message(message_id: str, **fields) -> dict[str, Any] | None:
    with _LOCK:
        data = _load_unlocked()
        record = data["messages"].get(message_id)
        if not isinstance(record, dict):
            return None
        record.update(fields)
        if record.get("status") == "deleted":
            data["pending_replies"] = {k: v for k, v in data["pending_replies"].items() if v != message_id}
        _save_unlocked(data)
        return dict(record)


def find_by_group_message(chat_id: int, group_message_id: int) -> str | None:
    with _LOCK:
        for message_id, record in _load_unlocked()["messages"].items():
            if not isinstance(record, dict):
                continue
            if (record.get("group_chat_id") == chat_id
                    and record.get("group_message_id") == group_message_id):
                return message_id
        return None
