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
    "online_exam": {"label": "آزمون آنلاین 📝", "parent": None, "category": "main", "default": True},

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
        # بک‌آپ خودکار دیتابیس (ارسال + پین در گروه بک‌آپ) و بازیابی خودکار از آخرین پین هنگام روشن‌شدن ربات.
        "backup_auto_enabled": True,
        "backup_restore_on_start": True,
    },
}

# مقصدهایی که مالک از پنل تنظیم می‌کند؛ اگر خالی باشند متغیر محیطی (BACKUP_GROUP_ID / MESSAGES_GROUP_ID) یا
# رفتار پیش‌فرض قبلی (گزارش طرح ماهانه و تک‌جلسه) استفاده می‌شود.
DESTINATION_FIELDS = ("backup_group_id", "messages_group_id", "single_session_group_id", "monthly_plan_group_id")

# فاصلهٔ ارسال بک‌آپ خودکار (دقیقه)
BACKUP_INTERVAL_DEFAULT = 60
BACKUP_INTERVAL_MIN = 5
BACKUP_INTERVAL_MAX = 10080  # ۷ روز

# وضعیت زمان‌اجرا (آخرین بک‌آپ، پین، خطا)؛ فقط توسط ماژول backup_manager نوشته می‌شود.
BACKUP_STATE_FIELDS = {
    "last_message_id": int,
    "last_chat_id": int,
    "last_sent_at": (int, float),
    "last_pinned_ok": bool,
    "last_records": int,
    "last_error": str,
}


# مقادیر قفل عضویت که ادمین از پنل تنظیم می‌کند؛ اگر خالی باشند مقدار متغیر محیطی استفاده می‌شود.
# support_url هم همین‌جا ذخیره می‌شود تا لینک پشتیبانی از پنل ادمین قابل‌تنظیم باشد.
MEMBERSHIP_FIELDS = ("group_id", "group_url", "channel_id", "channel_url", "support_url")


def _clean_number_text(value) -> str:
    """Strip invisible direction marks and convert Persian/Arabic digits to ASCII."""
    # علامت‌های نامرئی جهت‌نما که هنگام کپی از متن فارسی همراه عدد می‌آیند حذف می‌شوند.
    text = "".join(ch for ch in str(value) if ch not in "\u200e\u200f\u200c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff")
    text = text.strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    return text.replace("−", "-").replace("–", "-")


def normalize_chat_id(value):
    """Validate a Telegram chat id typed by an admin; returns int, or None to clear."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError("chat id must be an integer")
    try:
        number = int(_clean_number_text(value))
    except ValueError:
        raise ValueError("chat id must be an integer") from None
    if number == 0:
        raise ValueError("chat id must not be zero")
    return number


def normalize_membership_value(field: str, value):
    """Validate a panel-supplied membership ID/URL; returns int/str, or None to clear."""
    from urllib.parse import urlparse
    if field not in MEMBERSHIP_FIELDS:
        raise ValueError("unknown membership field")
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if field.endswith("_id"):
        return normalize_chat_id(value)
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
            "destinations": {},
            "backup": {"interval_minutes": BACKUP_INTERVAL_DEFAULT},
            "backup_state": {},
        }
        if isinstance(raw.get("destinations"), dict):
            for key, value in raw["destinations"].items():
                if key not in DESTINATION_FIELDS:
                    continue
                try:
                    clean_value = normalize_chat_id(value)
                except ValueError:
                    continue
                if clean_value is not None:
                    result["destinations"][key] = clean_value
        if isinstance(raw.get("backup"), dict):
            try:
                result["backup"]["interval_minutes"] = normalize_backup_interval(raw["backup"].get("interval_minutes"))
            except ValueError:
                pass
        if isinstance(raw.get("backup_state"), dict):
            for key, kind in BACKUP_STATE_FIELDS.items():
                value = raw["backup_state"].get(key)
                if isinstance(value, kind) and not (kind is int and isinstance(value, bool)):
                    result["backup_state"][key] = value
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
            "destinations": {},
            "backup": {"interval_minutes": BACKUP_INTERVAL_DEFAULT},
            "backup_state": {},
        }
        for key, value in (settings.get("destinations") or {}).items():
            if key not in DESTINATION_FIELDS:
                raise ValueError("unknown destination field")
            clean_value = normalize_chat_id(value)
            if clean_value is not None:
                clean["destinations"][key] = clean_value
        backup_cfg = settings.get("backup") or {}
        if "interval_minutes" in backup_cfg:
            clean["backup"]["interval_minutes"] = normalize_backup_interval(backup_cfg["interval_minutes"])
        for key, kind in BACKUP_STATE_FIELDS.items():
            value = (settings.get("backup_state") or {}).get(key)
            if isinstance(value, kind) and not (kind is int and isinstance(value, bool)):
                clean["backup_state"][key] = value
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


def normalize_backup_interval(value) -> int:
    """Validate the backup interval in minutes (accepts Persian digits); raises ValueError."""
    if isinstance(value, bool) or value is None:
        raise ValueError("interval must be a number of minutes")
    try:
        minutes = int(_clean_number_text(value))
    except ValueError:
        raise ValueError("interval must be a whole number of minutes") from None
    if not BACKUP_INTERVAL_MIN <= minutes <= BACKUP_INTERVAL_MAX:
        raise ValueError(f"interval must be between {BACKUP_INTERVAL_MIN} and {BACKUP_INTERVAL_MAX} minutes")
    return minutes


def destination_override(field: str):
    """Panel-set chat id for a destination, or None when the env var should be used."""
    if field not in DESTINATION_FIELDS:
        raise ValueError("unknown destination field")
    return load_settings()["destinations"].get(field)


def set_destination(field: str, value) -> None:
    """Persist (or clear, with None/blank) one destination chat id without touching other settings."""
    if field not in DESTINATION_FIELDS:
        raise ValueError("unknown destination field")
    clean_value = normalize_chat_id(value)
    with _LOCK:
        settings = load_settings()
        if clean_value is None:
            settings["destinations"].pop(field, None)
        else:
            settings["destinations"][field] = clean_value
        save_settings(settings)


def backup_interval_minutes() -> int:
    return load_settings()["backup"]["interval_minutes"]


def set_backup_interval(value) -> int:
    minutes = normalize_backup_interval(value)
    with _LOCK:
        settings = load_settings()
        settings["backup"]["interval_minutes"] = minutes
        save_settings(settings)
    return minutes


def get_backup_state() -> dict:
    return dict(load_settings()["backup_state"])


def update_backup_state(**fields) -> None:
    """Merge runtime backup state (last message id, time, error...) into the settings file."""
    unknown = set(fields) - set(BACKUP_STATE_FIELDS)
    if unknown:
        raise ValueError(f"unknown backup state fields: {sorted(unknown)}")
    with _LOCK:
        settings = load_settings()
        settings["backup_state"].update({k: v for k, v in fields.items() if v is not None})
        # زمان تغییر فایل دست نمی‌خورد تا بازیابی، ثبت وضعیت را «تنظیمات تازه‌تر» نبیند.
        before = os.stat(SETTINGS_FILE).st_mtime if os.path.exists(SETTINGS_FILE) else 0
        save_settings(settings)
        os.utime(SETTINGS_FILE, (before, before))
