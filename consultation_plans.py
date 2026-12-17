"""Catalog and validation helpers for FormulaOne consultation registrations."""
from __future__ import annotations

import re
from typing import Any

MONTHLY_PLANS = {
    "start": {"name": "استارت", "price": 1_650_000},
    "pitstop": {"name": "پیت‌استاپ", "price": 2_450_000},
    "pole_position": {"name": "پل‌پوزیشن", "price": 4_450_000},
}

SESSION_PLANS = {
    "psychology_session": {
        "name": "تک‌جلسه روانشناسی تحصیلی",
        "price": 690_000,
    },
    "analysis_session": {
        "name": "تک‌جلسه آنالیز تخصصی",
        "price": 690_000,
    },
}

NEW_DB_KEYS = ("psychology_session", "analysis_session")
LEGACY_DB_KEYS = ("monthly_plan", "free_analysis", "single_session")


def normalize_database(data: Any) -> dict:
    """Preserve legacy records while ensuring all consultation buckets exist."""
    if not isinstance(data, dict):
        data = {}
    result = dict(data)
    for key in LEGACY_DB_KEYS + NEW_DB_KEYS:
        if not isinstance(result.get(key), list):
            result[key] = []
    return result


def _label_is_full_name(label: str) -> bool:
    return "نام" in label and "خانوادگی" in label


def _label_is_plain_name(label: str) -> bool:
    return label.strip() in ("نام", "اسم", "نام شما")


def extract_full_name(details: str) -> str:
    """Accept both 'Name: value' and a label followed by its value on the next line.

    Only a real name label counts («نام و نام خانوادگی»، «نام»)؛ خطوطی مثل «نام مدرسه» یا «نام پدر»
    نباید به‌جای نام دانش‌آموز ثبت شوند.
    """
    lines = [line.strip() for line in (details or "").splitlines() if line.strip()]
    for matches in (_label_is_full_name, _label_is_plain_name):
        for index, line in enumerate(lines):
            if ":" not in line:
                continue
            label, value = line.split(":", 1)
            if not matches(label):
                continue
            value = value.strip()
            if value:
                return value
            if index + 1 < len(lines) and ":" not in lines[index + 1]:
                return lines[index + 1].strip()
    if lines and ":" not in lines[0]:
        return lines[0]
    return ""


def build_registration(*, user_id: int, username: str, name: str,
                       details: str, category: str, plan_name: str,
                       price: int | None) -> dict:
    """Build a registration record. `free_analysis` is free, so it takes price=None."""
    if category not in ("monthly_plan", "free_analysis") + NEW_DB_KEYS:
        raise ValueError("unknown consultation category")
    if not details.strip() or not name.strip():
        raise ValueError("name and details are required")
    is_free = category == "free_analysis"
    if is_free:
        if price is not None:
            raise ValueError("free_analysis has no price")
    elif not isinstance(price, int) or isinstance(price, bool) or price <= 0:
        raise ValueError("price must be a positive integer")
    import uuid
    from datetime import datetime, timezone
    record = {
        "registration_id": uuid.uuid4().hex,
        "id": int(user_id),
        "username": username,
        "name": name.strip(),
        "details": details.strip(),
        "plan": plan_name,
        "category": category,
        "status": "pending_followup",
        "followup_status": "new",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if not is_free:
        record["price_toman"] = price
    return record


MIN_FORM_LENGTH = 25
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
# موبایل یا تلفن ثابت ایران؛ فاصله و خط تیره بین ارقام مجاز است.
_PHONE = re.compile(
    r"(?<!\d)(?:(?:(?:\+|00)98[ \-]?|98|0)(?:[ \-()]*\d){10}|9(?:[ \-]*\d){9})(?!\d)"
)


def form_error(details: str) -> str:
    """Return a Persian error message for an unusable form, or '' when it is fine."""
    text = (details or "").strip()
    if len(text) < MIN_FORM_LENGTH:
        return "اطلاعات ارسالی خیلی کوتاه است. لطفاً همه موارد فرم را در یک پیام ارسال کنید."
    if not _PHONE.search(text.translate(_DIGITS)):
        return "شماره تماس معتبر پیدا نشد. لطفاً فرم را همراه شماره (مثلاً ۰۹۱۲۱۲۳۴۵۶۷) دوباره ارسال کنید."
    return ""


def has_active_registration(records: list, user_id: int, plan_name: str | None = None) -> bool:
    """True if the user has a request that is neither completed nor cancelled."""
    return any(
        isinstance(row, dict)
        and row.get("id") == user_id
        and (plan_name is None or row.get("plan") == plan_name)
        and row.get("followup_status", "new") not in ("completed", "cancelled")
        for row in records
    )
