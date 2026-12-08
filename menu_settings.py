"""Persistent, fail-safe menu visibility registry for the FormulaOne bot."""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
from typing import Dict, Any

SETTINGS_FILE = os.getenv("BOT_SETTINGS_FILE", "bot_settings.json")
logger = logging.getLogger(__name__)
_LOCK = threading.RLock()

# Stable IDs. Add every new user-facing menu item here before wiring its handler.
MENU_ITEMS: Dict[str, Dict[str, Any]] = {
    # Main menu
    "introduction_fields": {"label": "معرفی رشته‌ها 📚", "parent": None, "category": "main", "default": True},
    "free_analysis": {"label": "طرح آنالیز و تماس 🚀", "parent": None, "category": "main", "default": True},
    "anonymous_message": {"label": "ارسال پیام ناشناس📨", "parent": None, "category": "main", "default": True},
    "consultation_plans": {"label": "طرح های مشاوره 🎯", "parent": None, "category": "main", "default": True},
    "support": {"label": "ارتباط با پشتیبانی 👨🏻‍💻", "parent": None, "category": "main", "default": True},

    # Consultation submenu; child states remain independent when the parent is hidden.
    "monthly_plan": {"label": "طرح ماهانه 🛫", "parent": "consultation_plans", "category": "consultation", "default": True},
    "monthly_start": {"label": "پلن استارت", "parent": "monthly_plan", "category": "consultation", "default": True},
    "monthly_pitstop": {"label": "پلن پیت‌استاپ", "parent": "monthly_plan", "category": "consultation", "default": True},
    "monthly_pole_position": {"label": "پلن پل‌پوزیشن", "parent": "monthly_plan", "category": "consultation", "default": True},
    "psychology_session": {"label": "تک‌جلسه روانشناسی تحصیلی", "parent": "consultation_plans", "category": "consultation", "default": True},
    "analysis_session": {"label": "تک‌جلسه آنالیز تخصصی", "parent": "consultation_plans", "category": "consultation", "default": True},
    # Legacy entries are retained so old labels and callbacks can be safely blocked.
    "field_selection": {"label": "انتخاب رشته 👨🏻‍⚕", "parent": None, "category": "legacy", "default": False},
    "selection_plans": {"label": "طرح های انتخاب رشته", "parent": "field_selection", "category": "legacy", "default": True},
    "single_session": {"label": "طرح تک جلسه قدیمی", "parent": "consultation_plans", "category": "legacy", "default": False},

    # Web-app tools shown from older entry points; keeping them manageable prevents stale access.
    "rank_tool": {"label": "تخمین رتبه 🎯", "parent": None, "category": "tools", "default": True},
    "taraz_tool": {"label": "📊 تخمین تراز کنکور و نهایی", "parent": None, "category": "tools", "default": True},
}

MENU_CATEGORIES: Dict[str, str] = {
    "main": "منوی اصلی",
    "consultation": "زیرمنوی مشاوره",
    "tools": "ابزارهای تخمین",
    "legacy": "گزینه‌های قدیمی و انتخاب رشته",
    "other": "سایر دکمه‌ها",
}

DEFAULT_SETTINGS = {
    "schema_version": 2,
    "menu_visibility": {key: item["default"] for key, item in MENU_ITEMS.items()},
    "feature_flags": {
        "free_analysis_enabled": False,
        # قفل اجباری عضویت؛ پیش‌فرض روشن تا رفتار قبلی حفظ شود.
        "membership_group_lock": True,
        "membership_channel_lock": True,
    },
}


# مقادیر قفل عضویت که ادمین از پنل تنظیم می‌کند؛ اگر خالی باشند مقدار متغیر محیطی استفاده می‌شود.
MEMBERSHIP_FIELDS = ("group_id", "group_url", "channel_id", "channel_url")


def normalize_membership_value(field: str, value):
    """Validate a panel-supplied membership ID/URL; returns int/str, or None to clear."""
    from urllib.parse import urlparse
    if field not in MEMBERSHIP_FIELDS:
        raise ValueError("unknown membership field")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if field.endswith("_id"):
        if isinstance(value, bool):
            raise ValueError("chat id must be an integer")
        # علامت‌های نامرئی جهت‌نما که هنگام کپی از متن فارسی همراه عدد می‌آیند حذف می‌شوند.
        text = "".join(ch for ch in str(value) if ch not in "\u200e\u200f\u200c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff")
        text = text.strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        text = text.replace("−", "-").replace("–", "-")
        try:
            number = int(text)
        except ValueError:
            raise ValueError("chat id must be an integer") from None
        if number == 0:
            raise ValueError("chat id must not be zero")
        return number
    text = str(value).strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("url must start with http(s):// and include a host")
    return text


def _read_raw() -> dict:
    if not os.path.exists(SETTINGS_FILE):
        return {}
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        value = json.load(f)
    if not isinstance(value, dict):
        raise ValueError("settings root must be a JSON object")
    return value


def _backup_if_unreadable() -> None:
    """Before overwriting, keep a copy of an existing but corrupt settings file."""
    if not os.path.exists(SETTINGS_FILE):
        return
    try:
        _read_raw()
        return
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    backup = SETTINGS_FILE + ".bak"
    if os.path.exists(backup):
        backup = f"{SETTINGS_FILE}.{time.strftime('%Y%m%d-%H%M%S')}.bak"
    try:
        shutil.copy2(SETTINGS_FILE, backup)
        logger.warning("[settings] Corrupt %s was backed up to %s before being rewritten", SETTINGS_FILE, backup)
    except OSError as exc:
        logger.error("[settings] Could not back up corrupt %s: %s", SETTINGS_FILE, exc)


def load_settings() -> dict:
    """Load settings, fill newly introduced keys, and recover safely from bad JSON."""
    with _LOCK:
        try:
            raw = _read_raw()
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            # Never overwrite a malformed file automatically: preserve it for recovery.
            logger.error("[settings] Could not read %s: %s", SETTINGS_FILE, exc)
            raw = {}
        result = {
            "schema_version": DEFAULT_SETTINGS["schema_version"],
            "menu_visibility": dict(DEFAULT_SETTINGS["menu_visibility"]),
            "feature_flags": dict(DEFAULT_SETTINGS["feature_flags"]),
            "membership": {},
        }
        if isinstance(raw.get("membership"), dict):
            for key, value in raw["membership"].items():
                try:
                    clean_value = normalize_membership_value(key, value)
                except ValueError:
                    continue
                if clean_value is not None:
                    result["membership"][key] = clean_value
        if isinstance(raw.get("menu_visibility"), dict):
            for key, value in raw["menu_visibility"].items():
                if key in MENU_ITEMS and isinstance(value, bool):
                    result["menu_visibility"][key] = value
        if isinstance(raw.get("feature_flags"), dict):
            for key, value in raw["feature_flags"].items():
                if isinstance(value, bool) and key in result["feature_flags"]:
                    result["feature_flags"][key] = value
        return result


def save_settings(settings: dict) -> None:
    """Atomically persist validated settings."""
    with _LOCK:
        clean = {
            "schema_version": DEFAULT_SETTINGS["schema_version"],
            "menu_visibility": {},
            "feature_flags": {},
            "membership": {},
        }
        for key, value in (settings.get("membership") or {}).items():
            clean_value = normalize_membership_value(key, value)  # ValueError برای مقدار نامعتبر
            if clean_value is not None:
                clean["membership"][key] = clean_value
        visibility = settings.get("menu_visibility", {})
        flags = settings.get("feature_flags", {})
        for key in MENU_ITEMS:
            value = visibility.get(key, DEFAULT_SETTINGS["menu_visibility"][key])
            if not isinstance(value, bool):
                raise ValueError(f"menu visibility for {key} must be bool")
            clean["menu_visibility"][key] = value
        for key, default in DEFAULT_SETTINGS["feature_flags"].items():
            value = flags.get(key, default)
            if not isinstance(value, bool):
                raise ValueError(f"feature flag {key} must be bool")
            clean["feature_flags"][key] = value

        directory = os.path.dirname(os.path.abspath(SETTINGS_FILE))
        os.makedirs(directory, exist_ok=True)
        _backup_if_unreadable()
        fd, temp_path = tempfile.mkstemp(prefix=".bot_settings_", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(clean, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, SETTINGS_FILE)
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)


def is_visible(item_id: str) -> bool:
    settings = load_settings()
    item = MENU_ITEMS.get(item_id)
    if not item:
        return False
    current = item_id
    while current:
        if not settings["menu_visibility"].get(current, False):
            return False
        current = MENU_ITEMS.get(current, {}).get("parent")
    return True


def set_visibility(item_id: str, visible: bool) -> None:
    if item_id not in MENU_ITEMS or not isinstance(visible, bool):
        raise ValueError("unknown menu item or invalid visibility")
    settings = load_settings()
    settings["menu_visibility"][item_id] = visible
    save_settings(settings)


def reset_visibility(item_id: str) -> None:
    if item_id not in MENU_ITEMS:
        raise ValueError("unknown menu item")
    set_visibility(item_id, MENU_ITEMS[item_id]["default"])


def feature_enabled(flag: str) -> bool:
    return bool(load_settings()["feature_flags"].get(flag, False))


def set_feature_flag(flag: str, enabled: bool) -> None:
    """Persist a known feature flag without changing unrelated settings."""
    if flag not in DEFAULT_SETTINGS["feature_flags"] or not isinstance(enabled, bool):
        raise ValueError("unknown feature flag or invalid value")
    settings = load_settings()
    settings["feature_flags"][flag] = enabled
    save_settings(settings)


def membership_override(field: str):
    """Panel-set value for a membership field, or None when the env var should be used."""
    if field not in MEMBERSHIP_FIELDS:
        raise ValueError("unknown membership field")
    return load_settings()["membership"].get(field)


def set_membership_value(field: str, value) -> None:
    """Persist (or clear, with None/blank) one membership field without touching other settings."""
    clean_value = normalize_membership_value(field, value)
    settings = load_settings()
    if clean_value is None:
        settings["membership"].pop(field, None)
    else:
        settings["membership"][field] = clean_value
    save_settings(settings)
