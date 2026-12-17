"""Extra bot administrators.

The owner is the single ``ADMIN_ID`` from the environment. The owner can add or remove
admins and can grant that permission to chosen admins ("managers"). Extra admins come from two places:

* ``EXTRA_ADMIN_IDS`` (comma/space separated env var): permanent, survives redeploys,
  cannot be removed from the bot.
* ``admins.json`` (path from ``ADMINS_FILE``): managed from the owner's panel.
  Keep it on persistent storage, like the other JSON files.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()

_INVISIBLE = "\u200e\u200f\u200c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _file() -> str:
    return os.getenv("ADMINS_FILE", "admins.json")


def parse_user_id(value) -> int:
    """Return a positive Telegram user id from text (Persian digits allowed) or raise ValueError."""
    if isinstance(value, bool):
        raise ValueError("invalid user id")
    if isinstance(value, int):
        number = value
    else:
        text = "".join(ch for ch in str(value) if ch not in _INVISIBLE).strip().translate(_DIGITS)
        if not re.fullmatch(r"\d{4,15}", text):
            raise ValueError("invalid user id")
        number = int(text)
    if number <= 0:
        raise ValueError("invalid user id")
    return number


def _env_ids() -> set[int]:
    ids = set()
    for part in re.split(r"[,\s]+", os.getenv("EXTRA_ADMIN_IDS", "")):
        if part:
            try:
                ids.add(parse_user_id(part))
            except ValueError:
                logger.warning("[admins] ignoring invalid EXTRA_ADMIN_IDS entry")
    return ids


def _read_file(key: str = "admins") -> list[int]:
    try:
        with open(_file(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        values = data.get(key, []) if isinstance(data, dict) else []
        if not isinstance(values, list):
            values = []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("[admins] Could not read %s: %s", _file(), exc)
        return []
    ids = set()
    for value in values:  # یک مقدار نامعتبر نباید کل فهرست را خالی کند
        try:
            ids.add(parse_user_id(value))
        except ValueError:
            logger.warning("[admins] ignoring invalid %s entry in %s", key, _file())
    return sorted(ids)


def _file_is_corrupt() -> bool:
    try:
        with open(_file(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return not isinstance(data, dict)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True


def _write_file(ids: list[int], managers: list[int] | None = None) -> None:
    if _file_is_corrupt():
        # بازنویسی فایل خراب با فهرست ناقص، همهٔ ادمین‌ها را برای همیشه پاک می‌کرد.
        raise RuntimeError(f"{_file()} is unreadable; fix or restore it before changing admins")
    if managers is None:
        managers = _read_file("managers")
    path = _file()
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"admins": sorted(ids), "managers": sorted(set(managers))}, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def list_extra_admins() -> dict[int, str]:
    """Map admin id -> source ('env' or 'panel')."""
    with _LOCK:
        result = {uid: "panel" for uid in _read_file()}
        for uid in _env_ids():
            result[uid] = "env"
        return result


def is_extra_admin(user_id) -> bool:
    try:
        return int(user_id) in list_extra_admins()
    except (TypeError, ValueError):
        return False


def add_admin(user_id, owner_id: int = 0) -> str:
    """Add an admin. Returns 'added', 'exists' or 'owner'; raises ValueError for bad ids."""
    uid = parse_user_id(user_id)
    if owner_id and uid == owner_id:
        return "owner"
    with _LOCK:
        if uid in list_extra_admins():
            return "exists"
        _write_file(_read_file() + [uid], [x for x in _read_file("managers") if x != uid])
        return "added"


def remove_admin(user_id) -> str:
    """Remove a panel-managed admin. Returns 'removed', 'env' (cannot remove) or 'missing'."""
    uid = parse_user_id(user_id)
    with _LOCK:
        if uid in _env_ids():
            return "env"
        current = _read_file()
        if uid not in current:
            return "missing"
        _write_file([x for x in current if x != uid], [x for x in _read_file("managers") if x != uid])
        return "removed"


def is_manager(user_id) -> bool:
    """True if this admin was allowed by the owner to add/remove admins."""
    with _LOCK:
        return is_extra_admin(user_id) and int(user_id) in _read_file("managers")


def set_manager(user_id, allowed: bool) -> bool:
    """Grant or revoke the permission; False if the user is not an admin."""
    uid = parse_user_id(user_id)
    with _LOCK:
        if uid not in list_extra_admins():
            return False
        managers = [x for x in _read_file("managers") if x != uid]
        _write_file(_read_file(), managers + [uid] if allowed else managers)
        return True
