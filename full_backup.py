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


def apply(files: dict, *, include_admins: bool) -> None:
    for name, path in paths().items():
        data = files.get(name)
        if not isinstance(data, dict) or (name == "admins" and not include_admins):
            continue
        data = dict(data)
        if name == "users":
            data.update(_load(path) or {})  # کاربران جدید با بازیابی حذف نمی‌شوند
        if os.path.exists(path):
            shutil.copy2(path, f"{path}.{datetime.now():%Y%m%d_%H%M%S_%f}.bak")
        if name == "settings":
            data["backup_state"] = (_load(path) or {}).get("backup_state", {})
        fd, temp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(temp, path)
