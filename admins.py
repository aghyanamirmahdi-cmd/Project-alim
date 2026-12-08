"""Extra bot administrators.

The owner is the single ``ADMIN_ID`` from the environment; only the owner can add or
remove other admins. Extra admins come from two places:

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


def _read_file() -> list[int]:
    try:
        with open(_file(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        values = data.get("admins", []) if isinstance(data, dict) else []
        return sorted({parse_user_id(v) for v in values if isinstance(v, (int, str))})
    except FileNotFoundError:
        return []
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("[admins] Could not read %s: %s", _file(), exc)
        return []


def _write_file(ids: list[int]) -> None:
    path = _file()
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"admins": sorted(ids)}, handle, ensure_ascii=False, indent=2)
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
        _write_file(_read_file() + [uid])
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
        _write_file([x for x in current if x != uid])
        return "removed"
