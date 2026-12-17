"""هویت شرکت‌کننده: کاربر تلگرام (initData امضاشدهٔ Mini App) یا مهمان وب، و نشست امضاشده."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import parse_qsl

INIT_DATA_MAX_AGE = 2 * 3600
SESSION_TTL = 7 * 24 * 3600
SESSION_MAX_AGE = 30 * 24 * 3600  # سقف مطلق تمدید نشست
_FALLBACK_SECRET = secrets.token_bytes(32)


def _secret() -> bytes:
    explicit = os.getenv("EXAM_SECRET", "").strip()
    if explicit:
        return hashlib.sha256(("exam:" + explicit).encode()).digest()
    token = os.getenv("BOT_TOKEN", "").strip()
    if token:
        return hashlib.sha256(("exam-session:" + token).encode()).digest()
    return _FALLBACK_SECRET  # فقط برای اجرای محلی؛ با ری‌استارت نشست‌ها باطل می‌شوند


def verify_init_data(init_data: str, bot_token: str, *, max_age: int = INIT_DATA_MAX_AGE, now: float | None = None):
    """Telegram WebApp initData check (HMAC-SHA256). Returns the user dict, or None if invalid/expired."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret_key, check.encode(), hashlib.sha256).hexdigest()
    if not received or not hmac.compare_digest(expected, received):
        return None
    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if max_age and (now or time.time()) - auth_date > max_age:
        return None
    try:
        user = json.loads(pairs.get("user", "{}"))
    except ValueError:
        return None
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        return None
    return user


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(payload: dict, ttl: int = SESSION_TTL) -> str:
    body = dict(payload, exp=int(time.time()) + ttl)
    raw = _b64(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode())
    sig = _b64(hmac.new(_secret(), raw.encode(), hashlib.sha256).digest())
    return f"{raw}.{sig}"


def read_token(token: str):
    try:
        raw, sig = str(token or "").split(".", 1)
    except ValueError:
        return None
    expected = _b64(hmac.new(_secret(), raw.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        return None
    try:
        body = json.loads(_unb64(raw))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(body, dict) or body.get("exp", 0) < time.time():
        return None
    return body


def telegram_identity(user: dict) -> dict:
    name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p).strip()
    return {"key": f"tg:{user['id']}", "tg_id": user["id"], "name": (name or user.get("username") or "کاربر")[:80],
            "kind": "telegram"}


def guest_identity(name: str, guest_id: str | None = None) -> dict:
    name = " ".join(str(name or "").split())[:60]
    if len(name) < 2:
        raise ValueError("نام را کامل وارد کنید")
    gid = guest_id if guest_id and len(guest_id) == 32 and all(c in "0123456789abcdef" for c in guest_id) else secrets.token_hex(16)
    # کلید ذخیره‌شده از guest_id مشتق می‌شود تا داشتن بک‌آپ برای جعل هویت مهمان کافی نباشد
    key = "guest:" + hmac.new(_secret(), ("guest:" + gid).encode(), hashlib.sha256).hexdigest()[:32]
    return {"key": key, "tg_id": None, "name": name, "kind": "guest", "guest_id": gid}
