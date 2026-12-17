"""Telegram backup of the bot database: send + pin on a schedule, restore from the pinned message.

The module is deliberately free of `telegram` imports and of `app` imports so it can be unit-tested
with a fake bot. Everything that depends on the application (database path, validation, atomic write)
is passed in by the caller.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import menu_settings as settings_store

logger = logging.getLogger(__name__)

MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # حد دانلود فایل توسط ربات‌ها در Bot API
TEHRAN = timezone(timedelta(hours=3, minutes=30))  # ایران ساعت تابستانی ندارد

# اگر بازیابی هنگام روشن‌شدن با خطا تمام شود، تا رفع مشکل هیچ بک‌آپ جدیدی نباید جایگزین
# آخرین پین سالم شود؛ وگرنه یک دیتابیس خالی/ناقص می‌تواند بک‌آپ درست را از دور خارج کند.
_blocked_reason = ""


def _sign_key() -> bytes | None:
    secret = os.getenv("BACKUP_SECRET", "").strip() or os.getenv("BOT_TOKEN", "").strip()
    return hmac.new(secret.encode(), b"f1-backup-v1", hashlib.sha256).digest() if secret else None


def _canonical(data: dict) -> bytes:
    body = {k: v for k, v in data.items() if k != "_sig"}
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_backup(data: dict) -> dict:
    """امضای HMAC روی کل بک‌آپ تا فایلی که ربات نساخته (مثلاً فایلِ پیام ناشناس) بک‌آپ معتبر حساب نشود."""
    key = _sign_key()
    if key:
        data["_sig"] = hmac.new(key, _canonical(data), hashlib.sha256).hexdigest()
    return data


def verify_backup(data: dict):
    """True: امضای معتبر · False: امضای نادرست · None: بک‌آپ بدون امضا (نسخه‌های قبلی)."""
    sig = data.get("_sig")
    if not sig:
        return None
    key = _sign_key()
    return bool(key) and isinstance(sig, str) and hmac.compare_digest(
        sig, hmac.new(key, _canonical(data), hashlib.sha256).hexdigest())


def block_backups(reason: str) -> None:
    global _blocked_reason
    _blocked_reason = reason


def unblock_backups() -> None:
    global _blocked_reason
    _blocked_reason = ""


def blocked_reason() -> str:
    return _blocked_reason


def format_time(timestamp: Optional[float]) -> str:
    if not timestamp:
        return "—"
    return datetime.fromtimestamp(timestamp, TEHRAN).strftime("%Y-%m-%d %H:%M") + " (تهران)"


def format_interval(minutes: int) -> str:
    if minutes % 1440 == 0:
        return f"{minutes // 1440} روز"
    if minutes % 60 == 0:
        return f"{minutes // 60} ساعت"
    return f"{minutes} دقیقه"


def count_records(data) -> int:
    if not isinstance(data, dict):
        return 0
    return sum(len(value) for value in data.values() if isinstance(value, list))


@dataclass
class BackupOutcome:
    ok: bool
    pinned: bool = False
    message_id: Optional[int] = None
    records: int = 0
    skipped: str = ""   # no_group | no_database | empty_database | blocked
    error: str = ""


@dataclass
class RestoreOutcome:
    status: str          # restored | up_to_date | no_group | no_pinned | not_backup | invalid | too_large
    local_state: str = ""  # missing | unreadable | empty | ok
    records: int = 0
    message_id: Optional[int] = None
    message_date: Optional[datetime] = None
    detail: str = ""
    backup_copy: str = ""


async def _previous_backup_id(bot, chat_id: int, filename: str, state: dict) -> Optional[int]:
    """Message id of the backup pinned before this one (so it can be unpinned)."""
    if state.get("last_chat_id") == chat_id and state.get("last_message_id"):
        return int(state["last_message_id"])
    try:
        chat = await bot.get_chat(chat_id)
        pinned = getattr(chat, "pinned_message", None)
        document = getattr(pinned, "document", None)
        sender = getattr(pinned, "from_user", None)
        if document and document.file_name == filename and sender and sender.id == bot.id:
            return pinned.message_id
    except Exception as exc:  # noqa: BLE001 - only used for tidy-up
        logger.warning("[backup] could not inspect the currently pinned message: %s", exc)
    return None


async def send_backup(bot, chat_id: int, db_path: str, filename: str, *, label: str = "خودکار",
                      extras: Optional[Callable[[], dict]] = None) -> BackupOutcome:
    """Send the database file to `chat_id`, pin it, and unpin the previous backup."""
    if not chat_id:
        return BackupOutcome(False, skipped="no_group")
    if _blocked_reason:
        return BackupOutcome(False, skipped="blocked", error=_blocked_reason)
    try:
        with open(db_path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return BackupOutcome(False, skipped="no_database")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
        records = count_records(data)
    except (UnicodeDecodeError, ValueError):
        return BackupOutcome(False, error="فایل دیتابیس خوانا نیست؛ بک‌آپ ارسال نشد.")
    files = extras() if extras else {}
    state = settings_store.get_backup_state()
    # بدون ثبت‌نام: ارسال دستی (یا ادامهٔ همان) فقط وقتی تنظیماتی برای ذخیره هست؛ تا دیتابیسِ
    # خالیِ ناخواسته خودکار جای بک‌آپ سالم را نگیرد.
    if records == 0 and not (files and (label != "خودکار" or state.get("last_records") == 0)):
        return BackupOutcome(False, skipped="empty_database")
    if files:
        data["_bot_files"] = files
    data.pop("_sig", None)
    raw = json.dumps(sign_backup(data), ensure_ascii=False, indent=2).encode("utf-8")

    old_id = await _previous_backup_id(bot, chat_id, filename, state)
    caption = (
        f"📦 بک‌آپ {label} دیتابیس\n"
        f"🕒 {format_time(time.time())}\n"
        f"📊 مجموع رکوردها: {records}"
    )
    try:
        sent = await bot.send_document(
            chat_id=chat_id, document=raw, filename=filename, caption=caption, disable_notification=True
        )
    except Exception as exc:  # noqa: BLE001
        message = f"ارسال بک‌آپ ناموفق بود: {exc}"
        logger.error("[backup] %s", message)
        settings_store.update_backup_state(last_error=message[:500])
        return BackupOutcome(False, error=message)

    pinned = True
    error = ""
    try:
        await bot.pin_chat_message(chat_id=chat_id, message_id=sent.message_id, disable_notification=True)
    except Exception as exc:  # noqa: BLE001
        pinned = False
        error = f"بک‌آپ ارسال شد ولی پین نشد (ربات باید ادمین با دسترسی «پین پیام» باشد): {exc}"
        logger.error("[backup] %s", error)

    if pinned and old_id and old_id != sent.message_id:
        try:
            await bot.unpin_chat_message(chat_id=chat_id, message_id=old_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[backup] could not unpin the previous backup %s: %s", old_id, exc)

    settings_store.update_backup_state(
        last_message_id=sent.message_id,
        last_chat_id=chat_id,
        last_sent_at=time.time(),
        last_pinned_ok=pinned,
        last_records=records,
        last_error=error[:500],
    )
    return BackupOutcome(True, pinned=pinned, message_id=sent.message_id, records=records, error=error)


def _inspect_local(db_path: str, validate: Callable[[str], dict]):
    """Return (state, data): state is missing | unreadable | empty | ok."""
    if not os.path.exists(db_path):
        return "missing", None
    try:
        data = validate(db_path)
    except (OSError, ValueError):  # JSONDecodeError is a ValueError
        return "unreadable", None
    return ("ok" if count_records(data) else "empty"), data


async def restore_latest_pinned(
    bot,
    chat_id: int,
    db_path: str,
    filename: str,
    validate: Callable[[str], dict],
    write: Callable[[dict], None],
    *,
    force: bool = False,
    extras: Optional[Callable[[], dict]] = None,
    extras_mtime: Optional[Callable[[], float]] = None,
) -> RestoreOutcome:
    """Load the newest pinned backup of `chat_id` and, when appropriate, make it the live database.

    Without `force` the pinned backup replaces the local database only if the local one is missing,
    unreadable or empty, or if the backup is newer than the local file and its content differs.
    A copy of whatever is replaced is always kept next to it as `<db>.<timestamp>.bak`.
    Network/API failures propagate as exceptions so the caller can retry and block new backups.
    """
    local_state, local_data = _inspect_local(db_path, validate)
    files = extras() if extras else {}
    if files and local_data is not None:
        local_data = {**local_data, "_bot_files": files}
        local_state = "ok"
    if not chat_id:
        return RestoreOutcome("no_group", local_state=local_state)
    chat = await bot.get_chat(chat_id)
    pinned = getattr(chat, "pinned_message", None)
    if pinned is None:
        return RestoreOutcome("no_pinned", local_state=local_state)
    document = getattr(pinned, "document", None)
    sender = getattr(pinned, "from_user", None)
    # فقط فایلی که خود ربات فرستاده پذیرفته می‌شود؛ وگرنه هر عضو گروه با پین یک فایل جعلی
    # می‌توانست هنگام روشن‌شدن دیتابیس و فهرست ادمین‌ها را عوض کند.
    if document is None or document.file_name != filename or sender is None or sender.id != bot.id:
        return RestoreOutcome("not_backup", local_state=local_state, message_id=pinned.message_id)
    if document.file_size and document.file_size > MAX_DOWNLOAD_BYTES:
        return RestoreOutcome("too_large", local_state=local_state, message_id=pinned.message_id)

    fd, temp_path = tempfile.mkstemp(prefix=".restore_", suffix=".json")
    os.close(fd)
    try:
        telegram_file = await bot.get_file(document.file_id)
        await telegram_file.download_to_drive(temp_path)
        try:
            backup_data = validate(temp_path)
            with open(temp_path, "r", encoding="utf-8-sig") as handle:
                raw_backup = json.load(handle)  # امضا روی همان محتوای خام بررسی می‌شود، نه نسخهٔ نرمال‌شده
        except (OSError, ValueError) as exc:
            return RestoreOutcome("invalid", local_state=local_state, message_id=pinned.message_id, detail=str(exc))
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)

    signature = verify_backup(raw_backup) if isinstance(raw_backup, dict) else None
    if signature is False:
        return RestoreOutcome("invalid", local_state=local_state, message_id=pinned.message_id,
                              detail="امضای بک‌آپ نامعتبر است")
    backup_data.pop("_sig", None)
    if signature is None:
        # بک‌آپ بدون امضا (ساخت نسخه‌های قبلی): فقط اگر شکل پیام بک‌آپ خود ربات را دارد، و بدون ادمین‌ها و مقصدها.
        caption = getattr(pinned, "caption", "") or ""
        if getattr(pinned, "reply_markup", None) is not None or not caption.startswith("📦"):
            return RestoreOutcome("not_backup", local_state=local_state, message_id=pinned.message_id)
        backup_data["_untrusted"] = True

    message_date = pinned.date
    backup_records = count_records(backup_data)

    replace = force or local_state in ("missing", "unreadable", "empty")
    detail = ""
    if not replace:
        local_mtime = datetime.fromtimestamp(os.path.getmtime(db_path), timezone.utc)
        if extras_mtime:
            local_mtime = max(local_mtime, datetime.fromtimestamp(extras_mtime(), timezone.utc))
        compare = local_data
        backup_cmp = {k: v for k, v in backup_data.items() if k != "_untrusted"}
        if "_bot_files" not in backup_cmp:  # بک‌آپ قدیمی فقط دیتابیس دارد
            compare = {k: v for k, v in local_data.items() if k != "_bot_files"}
        if compare == backup_cmp:
            detail = "identical"
        elif message_date and message_date > local_mtime:
            replace = True
        else:
            detail = "local_newer"

    backup_copy = ""
    if replace:
        if os.path.exists(db_path):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup_copy = f"{db_path}.{stamp}.bak"
            shutil.copy2(db_path, backup_copy)
        write(backup_data)

    # زمان‌بندی بک‌آپ خودکار از روی همین پین ادامه پیدا می‌کند (حتی اگر فایل تنظیمات پاک شده باشد).
    settings_store.update_backup_state(
        last_message_id=pinned.message_id,
        last_chat_id=chat_id,
        last_sent_at=message_date.timestamp() if message_date else time.time(),
        last_pinned_ok=True,
        last_error="",
    )
    return RestoreOutcome(
        "restored" if replace else "up_to_date",
        local_state=local_state,
        records=backup_records,
        message_id=pinned.message_id,
        message_date=message_date,
        detail=detail,
        backup_copy=backup_copy,
    )


async def scheduler_loop(tick: Callable[[], "asyncio.Future"], *, seconds: float = 30) -> None:
    """Call `tick()` forever; errors are logged and never stop the loop."""
    while True:
        try:
            await asyncio.sleep(seconds)
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("[backup] scheduler tick failed")
