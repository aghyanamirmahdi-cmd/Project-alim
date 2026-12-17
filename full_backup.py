"""Bot settings that travel inside the database backup (key ``_bot_files``).

Anonymous-message routing is deliberately left out: it maps each message to its sender, and
everyone in the backup group could read it.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from datetime import datetime

import admins
import bot_messages
import broadcast
import menu_settings

try:  # [exam-integration]
    from exam import store as exam_store
except Exception:  # noqa: BLE001
    exam_store = None

KEY = "_bot_files"


def paths() -> dict:
    return {"settings": menu_settings.SETTINGS_FILE, "messages": bot_messages._file(), "admins": admins._file(),
            "users": broadcast.USERS_FILE}


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def collect() -> dict:
    files = {}
    if exam_store is not None:  # [exam-integration] بانک سؤال و نتایج آزمون آنلاین
        try:
            snap = exam_store.snapshot()
            if snap.get("questions") or snap.get("attempts"):
                files["exam"] = snap
        except Exception:  # noqa: BLE001
            pass
    for name, path in paths().items():
        data = _load(path)
        if data is not None:
            if name == "settings":
                data.pop("backup_state", None)  # وضعیت زمان‌اجرا، نه تنظیمات
            files[name] = data
    return files


def newest_mtime() -> float:
    return max((os.path.getmtime(p) for name, p in paths().items()
                if name != "users" and os.path.exists(p)), default=0.0)


def _clean_admins(data: dict) -> dict:
    """فقط شناسه‌های معتبر کاربر از بک‌آپ پذیرفته می‌شوند."""
    import admins as admin_store

    cleaned = {}
    for key in ("admins", "managers"):
        values = data.get(key, [])
        ids = set()
        for value in values if isinstance(values, list) else []:
            try:
                ids.add(admin_store.parse_user_id(value))
            except ValueError:
                continue
        cleaned[key] = sorted(ids)
    return cleaned


def apply(files: dict, *, include_admins: bool) -> None:
    if exam_store is not None and isinstance(files.get("exam"), dict):  # [exam-integration]
        try:
            exam_store.restore_snapshot(files["exam"])
        except Exception:  # noqa: BLE001
            pass
    for name, path in paths().items():
        data = files.get(name)
        if not isinstance(data, dict) or (name == "admins" and not include_admins):
            continue
        data = dict(data)
        if name == "admins":
            data = _clean_admins(data)
        if name == "users":
            data.update(_load(path) or {})  # کاربران جدید با بازیابی حذف نمی‌شوند
        if os.path.exists(path):
            shutil.copy2(path, f"{path}.{datetime.now():%Y%m%d_%H%M%S_%f}.bak")
        if name == "settings":
            current = _load(path) or {}
            data["backup_state"] = current.get("backup_state", {})
            if not include_admins:  # فقط مالک (یا بک‌آپ امضاشدهٔ خود ربات) مقصدها و قفل عضویت را عوض می‌کند
                for key in ("destinations", "membership"):
                    if key in current:
                        data[key] = current[key]
                    else:
                        data.pop(key, None)
        fd, temp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(temp, path)
