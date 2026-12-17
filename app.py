import os
import json
import logging
import asyncio
import threading
import uuid
import hashlib
import html
import hmac
import re
import secrets
import shutil
import tempfile
import time
from datetime import datetime
from flask import Flask, request, send_from_directory
from urllib.parse import urlparse
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardRemove,
    KeyboardButton,
    WebAppInfo
)

from telegram.ext import (
    ApplicationBuilder,
    BaseUpdateProcessor,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
    TypeHandler,
    ContextTypes,
    filters,
)
from env_utils import env_int
from takhmin_taraz import (
    WEBAPP_URL,
    get_takhmin_keyboard_button,
    handle_webapp_data as takhmin_handle_webapp_data
)
from rank import (
    get_rank_keyboard_button,
    get_rank_menu_keyboard,
    handle_webapp_data as rank_handle_webapp_data
)

from entekhab_reshteh import (
    get_selection_menu_keyboard,
    handle_selection_menu,
    handle_selection_plans,
    register_selection_routes
)

from menu_settings import (
    MENU_ITEMS, MENU_CATEGORIES, MEMBERSHIP_FIELDS, load_settings, save_settings, is_visible,
    set_visibility, reset_visibility, feature_enabled, set_feature_flag, set_membership_value,
    membership_override, DESTINATION_FIELDS, BACKUP_INTERVAL_MIN, BACKUP_INTERVAL_MAX, set_destination, destination_override,
    backup_interval_minutes, set_backup_interval, get_backup_state, normalize_backup_interval,
)
import backup_manager
import broadcast
import full_backup
import admin_guide
import anonymous_messages as anon_store
import admins as admin_store
import bot_messages as msgs
import exam as exam_module  # [exam-integration]
from consultation_plans import (
    MONTHLY_PLANS, SESSION_PLANS, normalize_database, build_registration,
    extract_full_name, LEGACY_DB_KEYS, NEW_DB_KEYS,
    form_error
)

# ------------------ تنظیمات اصلی ------------------
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("formulaone")
# کتابخانهٔ httpx در سطح INFO کل آدرس درخواست را لاگ می‌کند که شامل توکن ربات است.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = env_int("ADMIN_ID")
BASE_URL = os.getenv("BASE_URL", "").rstrip("/")


def msg(key: str, **values) -> str:
    """متن پیام یک دکمه: نسخهٔ ویرایش‌شده توسط ادمین، وگرنه پیش‌فرض داخل کد."""
    return msgs.render(key, **values)


MAX_FLOOD_WAIT = 30  # ثانیه


TELEGRAM_TEXT_LIMIT = 4096


def split_long_text(text: str, limit: int = 4000) -> list:
    """تکه‌کردن متن بلند در مرز خط‌ها (در صورت نیاز در مرز نویسه)."""
    parts, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts or [text[:limit]]


async def send_msg(update, key: str, *, reply_markup=None, parse_mode=None, values=None, last_only=False):
    """همهٔ پیام‌های یک دکمه را به ترتیب می‌فرستد.

    کیبورد/دکمه زیر آخرین پیام می‌آید تا بعد از همهٔ متن‌ها دیده شود. parse_mode فقط
    برای متن اصلی است؛ پیام‌های اضافه همیشه متن ساده‌اند.
    """
    texts = []
    for index, text in enumerate(msgs.render_all(key, **(values or {}))):
        # متن پس از جایگزینی متغیرها (مثلاً فهرست مشاوران) ممکن است از سقف ۴۰۹۶ نویسه بیشتر شود.
        if index == 0 and parse_mode and len(text) > TELEGRAM_TEXT_LIMIT:
            # تکه‌کردن متن HTML برچسب‌ها را می‌شکند؛ متن ساده (بدون برچسب) فرستاده می‌شود.
            parse_mode = None
            text = html.unescape(re.sub(r"<[^>]+>", "", text))
        texts.extend(split_long_text(text) if len(text) > TELEGRAM_TEXT_LIMIT else [text])
    if last_only and texts:
        # فقط پیامی که دکمه زیرش می‌آید ارسال می‌شود؛ پیام‌های فقط‌متن حذف می‌شوند.
        # parse_mode فقط برای متن اصلی بود، پس با حذف آن دیگر اعمال نمی‌شود.
        texts = texts[-1:]
        if len(texts) == 1 and len(msgs.render_all(key, **(values or {}))) > 1:
            parse_mode = None
    for number, text in enumerate(texts):
        kwargs = {}
        if parse_mode and number == 0:
            kwargs["parse_mode"] = parse_mode
        if reply_markup is not None and number == len(texts) - 1:
            kwargs["reply_markup"] = reply_markup
        try:
            try:
                await update.message.reply_text(text, **kwargs)
            except Exception as exc:
                # محدودیت سرعت تلگرام: یک بار صبر و تلاش دوباره
                wait = getattr(exc, "retry_after", None)
                if not isinstance(wait, (int, float)) or wait > MAX_FLOOD_WAIT:
                    raise
                await asyncio.sleep(wait)
                await update.message.reply_text(text, **kwargs)
        except Exception as exc:
            if len(texts) == 1:
                raise
            # خرابی یک پیام نباید بقیهٔ پیام‌ها و ادامهٔ کار (ثبت‌نام و گزارش) را متوقف کند.
            logger.error(f"[messages] {key} part {number + 1}/{len(texts)} failed: {exc}")
            if "reply_markup" in kwargs:
                # کیبورد نباید با شکست آخرین بخش گم شود.
                try:
                    await update.message.reply_text("⬇️", reply_markup=reply_markup)
                except Exception as inner:  # noqa: BLE001
                    logger.error(f"[messages] {key} keyboard fallback failed: {inner}")


def is_owner(user_id) -> bool:
    """مالک ربات (ADMIN_ID محیطی)؛ فقط او می‌تواند ادمین اضافه/حذف کند و دیتابیس را جایگزین کند."""
    return bool(ADMIN_ID) and user_id == ADMIN_ID


def is_admin(user_id) -> bool:
    """مالک یا هر ادمینی که از پنل / EXTRA_ADMIN_IDS اضافه شده است."""
    return is_owner(user_id) or admin_store.is_extra_admin(user_id)


LOG_GROUP_ID = env_int("LOG_GROUP_ID")
TARH1_GROUP_ID = env_int("TARH1_GROUP_ID")
TARH2_GROUP_ID = env_int("TARH2_GROUP_ID")
TARH3_GROUP_ID = env_int("TARH3_GROUP_ID")
TAKHMIN = env_int("TAKHMIN")

BACKUP_GROUP_ID = env_int("BACKUP_GROUP_ID")
WEBHOOK_URL = os.getenv("WEBHOOK_URL")
# Shared secret Telegram sends in X-Telegram-Bot-Api-Secret-Token; rejects forged webhook calls.
# If WEBHOOK_SECRET is unset, a random one is generated per process (set_webhook re-registers it on each start).
WEBHOOK_SECRET = (os.getenv("WEBHOOK_SECRET", "").strip() or secrets.token_urlsafe(32))
MESSAGES_GROUP_ID = env_int("MESSAGES_GROUP_ID")

MAIN_GROUP_ID = env_int("MAIN_GROUP_ID")
MAIN_CHANNEL_ID = env_int("MAIN_CHANNEL_ID")

MAIN_GROUP_URL = os.getenv("MAIN_GROUP_URL", "").strip()
MAIN_CHANNEL_URL = os.getenv("MAIN_CHANNEL_URL", "").strip()
for _config_name, _config_value in (("MAIN_GROUP_URL", MAIN_GROUP_URL), ("MAIN_CHANNEL_URL", MAIN_CHANNEL_URL)):
    if _config_value and (urlparse(_config_value).scheme not in ("https", "http") or not urlparse(_config_value).netloc):
        logger.warning(f"[config] {_config_name} is invalid; membership gate will remain unavailable")
        if _config_name == "MAIN_GROUP_URL":
            MAIN_GROUP_URL = ""
        else:
            MAIN_CHANNEL_URL = ""
SUPPORT_URL = os.getenv("SUPPORT_URL", "").strip()
if SUPPORT_URL and (urlparse(SUPPORT_URL).scheme not in ("https", "http") or not urlparse(SUPPORT_URL).netloc):
    logger.warning("[config] SUPPORT_URL is invalid; support button will be unavailable")
    SUPPORT_URL = ""


def get_support_url() -> str:
    """لینک پشتیبانی: مقدار تنظیم‌شده در پنل، وگرنه SUPPORT_URL از محیط."""
    return membership_override("support_url") or SUPPORT_URL


MONTHLY_INTRO_VIDEO_FILE_ID = os.getenv("MONTHLY_INTRO_VIDEO_FILE_ID", "").strip()

DB_FILE = "database.json"


def get_backup_group_id() -> int:
    """گروه بک‌آپ: مقدار تنظیم‌شده در پنل، وگرنه BACKUP_GROUP_ID از محیط."""
    return destination_override("backup_group_id") or BACKUP_GROUP_ID


def get_messages_group_id() -> int:
    """گروه پیام‌های ناشناس: مقدار تنظیم‌شده در پنل، وگرنه MESSAGES_GROUP_ID از محیط."""
    return destination_override("messages_group_id") or MESSAGES_GROUP_ID


def get_single_session_group_id() -> int:
    """گروه درخواست‌های طرح تک‌جلسه (روانشناسی تحصیلی و آنالیز تخصصی): پنل، وگرنه رفتار قبلی (LOG → بک‌آپ → مالک)."""
    return destination_override("single_session_group_id") or LOG_GROUP_ID or get_backup_group_id() or ADMIN_ID


def get_monthly_plan_group_id() -> int:
    """گروه درخواست‌های طرح ماهانه: پنل، وگرنه رفتار قبلی (TARH1 → LOG → بک‌آپ → مالک)."""
    return (destination_override("monthly_plan_group_id") or TARH1_GROUP_ID or LOG_GROUP_ID
            or get_backup_group_id() or ADMIN_ID)

# مسیر خودکار /static غیرفعال است تا صفحه‌های HTML مخفی از آن باز نشوند.
app = Flask(
    __name__,
    static_folder=None
)
register_selection_routes(app)
tg_app = None  # ساخته‌شدن ربات پس از اعتبارسنجی تنظیمات، در نقطه ورود
bot_loop = asyncio.new_event_loop()
bot_started = False
bot_start_error = None

# با هر ری‌استارت برنامه یک شناسه جدید ساخته می‌شود
BOT_SESSION_ID = str(uuid.uuid4())


# ------------------ توابع مدیریت دیتابیس ------------------
def load_db():
    default_data = normalize_database({})
    if not os.path.exists(DB_FILE):
        save_db_sync(default_data)
        return default_data
    try:
        with open(DB_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("database root must be a JSON object")
        # افزودن کلیدهای جدید بدون حذف یا تغییر سوابق قبلی
        return normalize_database(data)
    except (json.JSONDecodeError, OSError, ValueError) as exc:
        # دیتابیس خراب را با دیتابیس خالی جایگزین نکن؛ جلوی از دست رفتن داده را بگیر.
        logger.warning(f"[database] Refusing to overwrite unreadable {DB_FILE}: {exc}")
        raise RuntimeError(f"Database {DB_FILE} is unreadable; restore a backup before continuing") from exc


def save_db_sync(data):
    import tempfile
    import shutil
    directory = os.path.dirname(os.path.abspath(DB_FILE))
    os.makedirs(directory, exist_ok=True)
    # Keep one immutable pre-change copy before the first write to an existing database.
    migration_backup = DB_FILE + ".pre_migration.bak"
    if os.path.exists(DB_FILE) and not os.path.exists(migration_backup):
        shutil.copy2(DB_FILE, migration_backup)
    fd, temp_path = tempfile.mkstemp(prefix=".database_", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(normalize_database(data), handle, ensure_ascii=False, indent=4)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, DB_FILE)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


PINNED_BACKUP_DELAY = 20  # ثانیه
_pending_backup_task = None


def schedule_pinned_backup():
    global _pending_backup_task
    if _pending_backup_task is not None and not _pending_backup_task.done():
        return  # بک‌آپ زمان‌بندی‌شده همهٔ تغییرات تا آن لحظه را شامل می‌شود
    _pending_backup_task = asyncio.get_running_loop().create_task(_pinned_backup_after_delay())


async def _pinned_backup_after_delay():
    await asyncio.sleep(PINNED_BACKUP_DELAY)
    await flush_pinned_backup()


async def flush_pinned_backup():
    """ارسال و پین بک‌آپ تغییرات؛ در صورت شکست یک نسخهٔ پین‌نشده می‌فرستد."""
    try:
        outcome = await run_backup_now("پس از تغییر")
        if outcome.ok:
            return
        logger.warning(f"[database] pinned backup skipped: {outcome.skipped or outcome.error}")
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Pinned backup error: {exc}")
    await send_unpinned_backup()


async def send_unpinned_backup():
    backup_group = get_backup_group_id()
    if not backup_group or tg_app is None:
        return
    try:
        bundle = {**load_db(), full_backup.KEY: full_backup.collect()}
        await tg_app.bot.send_document(
            chat_id=backup_group, filename=DB_FILE,
            document=json.dumps(backup_manager.sign_backup(bundle), ensure_ascii=False, indent=2).encode("utf-8"),
            caption="📦 نسخه پشتیبان دیتابیس بروزرسانی شد (پین نشده)"
        )
    except Exception as exc:
        logger.error(f"Backup Error: {exc}")


async def save_db_and_backup(data):
    save_db_sync(data)
    backup_group = get_backup_group_id()
    if not backup_group:
        logger.warning("[database] BACKUP_GROUP_ID is not configured; local save completed without Telegram backup")
        return
    if tg_app is None:
        logger.warning("[database] Telegram application is not initialized; local save completed without Telegram backup")
        return
    # بازیابی هنگام روشن‌شدن فقط پیام پین‌شده را می‌خواند؛ پس اگر بک‌آپ خودکار روشن است، چند ثانیه بعد از
    # تغییر یک بک‌آپ پین‌شده فرستاده می‌شود (چند تغییر پشت‌سرهم با یک پین). کاربر منتظر آن نمی‌ماند.
    if feature_enabled("backup_auto_enabled") and not backup_manager.blocked_reason():
        schedule_pinned_backup()
        return
    # بک‌آپ خودکار خاموش یا متوقف است (مثلاً بازیابی ناموفق): مثل قبل یک نسخهٔ پین‌نشده فرستاده می‌شود.
    await send_unpinned_backup()

# ------------------ هندلرهای ربات ------------------


def can_manage_admins(user_id) -> bool:
    """مالک، یا ادمینی که مالک به او اجازهٔ مدیریت ادمین‌ها داده است."""
    return is_owner(user_id) or admin_store.is_manager(user_id)


def get_admin_keyboard(user_id=None):
    """کیبورد پنل ادمین. دکمهٔ مدیریت ادمین‌ها فقط برای مالک و ادمین‌های مجاز است."""
    labels = [
        label for label in ADMIN_PANEL_BUTTONS
        if user_id is None or label not in ADMIN_MANAGER_BUTTONS or can_manage_admins(user_id)
    ]
    return ReplyKeyboardMarkup([[label] for label in labels], resize_keyboard=True)


def keyboard_for(user_id: int):
    """ادمین کیبورد پنل را می‌گیرد؛ سایرین منوی اصلی کاربر را."""
    return get_admin_keyboard(user_id) if is_admin(user_id) else get_main_menu_keyboard()


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    context.user_data.clear()  # ریست کردن وضعیت کاربر
    context.user_data["bot_session_id"] = BOT_SESSION_ID

    if is_admin(user_id):
        await release_reply(context.bot, user_id)
        await update.message.reply_text("خوش آمدید ادمین عزیز. پنل مدیریت:",
                                        reply_markup=get_admin_keyboard(user_id))
    else:
        kb = get_main_menu_keyboard()

        await send_msg(update, "welcome",
                                        reply_markup=kb)


MEMBERSHIP_KINDS = {"group": "گروه", "channel": "کانال"}


def membership_config() -> dict:
    """Effective lock settings per kind: panel value first, then env var.

    Returns {"group": {"id", "url", "locked"}, "channel": {...}}.
    """
    settings = load_settings()
    override = settings["membership"]
    env = {
        "group": (MAIN_GROUP_ID, MAIN_GROUP_URL),
        "channel": (MAIN_CHANNEL_ID, MAIN_CHANNEL_URL),
    }
    return {
        kind: {
            "id": override.get(f"{kind}_id") or env[kind][0],
            "url": override.get(f"{kind}_url") or env[kind][1],
            "locked": bool(settings["feature_flags"].get(f"membership_{kind}_lock", True)),
        }
        for kind in MEMBERSHIP_KINDS
    }


_owner_notice_at: dict = {}


async def notify_owner_throttled(kind: str, text: str, every_seconds: int = 3600):
    """هشدار پیکربندی به مالک، حداکثر یک بار در هر بازه برای هر نوع."""
    now = time.time()
    if now - _owner_notice_at.get(kind, 0) < every_seconds:
        return
    _owner_notice_at[kind] = now
    try:
        await notify_owner(text)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Owner notice failed: {exc}")


async def check_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Require membership in the locked destinations; never use guessed IDs/URLs."""
    user_id = update.effective_user.id
    if is_admin(user_id):
        return True
    config = membership_config()
    locked = {kind: cfg for kind, cfg in config.items() if cfg["locked"]}
    if not locked:
        return True  # ادمین هر دو قفل را خاموش کرده است

    missing = [MEMBERSHIP_KINDS[kind] for kind, cfg in locked.items() if not cfg["id"] or not cfg["url"]]
    if missing:
        await update.effective_message.reply_text(
            "عضویت اجباری هنوز به‌درستی پیکربندی نشده است. لطفاً بعداً تلاش کنید."
        )
        logger.warning("[membership] Missing configuration for: " + ", ".join(missing))
        await notify_owner_throttled(
            "membership_config",
            "⚠️ قفل عضویت روشن است ولی شناسه یا لینک " + "، ".join(missing) + " تنظیم نشده؛ "
            "کاربران به بخش‌های قفل‌شده دسترسی ندارند. از «مدیریت منو و امکانات» آن را تنظیم یا خاموش کنید.")
        return False

    async def is_member(chat_id: int):
        """True/False برای وضعیت قطعی؛ None وقتی API تلگرام جواب قطعی نداده است."""
        try:
            member = await context.bot.get_chat_member(chat_id, user_id)
            return member.status in ("creator", "administrator", "member") or (
                member.status == "restricted" and bool(member.is_member)
            )
        except Exception as exc:
            logger.error(f"[membership] Could not verify {chat_id}: {exc}")
            return None

    kinds = list(locked)
    results = dict(zip(kinds, await asyncio.gather(*(is_member(locked[k]["id"]) for k in kinds))))
    if all(value is True for value in results.values()):
        return True

    # عضویت‌نداشتن فقط وقتی اعلام می‌شود که API قطعاً False برگردانده باشد.
    not_in = [kind for kind in kinds if results[kind] is False]
    if not not_in:
        await update.effective_message.reply_text(
            "در حال حاضر بررسی عضویت شما ممکن نیست. لطفاً چند لحظه بعد دوباره تلاش کنید."
        )
        await notify_owner_throttled(
            "membership_check",
            "⚠️ ربات نمی‌تواند عضویت کاربران را بررسی کند و بخش‌های قفل‌شده برای همه بسته است. "
            "ربات باید در کانال/گروه قفل‌شده ادمین باشد و شناسه‌ها درست باشند.")
        return False

    buttons = []
    if "channel" in not_in:
        buttons.append(InlineKeyboardButton("عضویت در کانال", url=locked["channel"]["url"]))
    if "group" in not_in:
        buttons.append(InlineKeyboardButton("عضویت در گروه", url=locked["group"]["url"]))
    if len(not_in) == 2:
        message = "برای استفاده از این بخش، ابتدا در کانال و گروه مجموعه عضو شوید."
    else:
        message = f"برای استفاده از این بخش، ابتدا در {MEMBERSHIP_KINDS[not_in[0]]} مجموعه عضو شوید."
    await update.effective_message.reply_text(message, reply_markup=InlineKeyboardMarkup([buttons]))
    return False

def load_consultants_text():
    """Read the single source of truth (consultants.json); show a neutral message if absent/corrupt."""
    path = os.getenv("CONSULTANTS_FILE", "consultants.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            values = json.load(handle)
        if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
            raise ValueError("consultants file must be a list of objects")
        lines = []
        for index, item in enumerate(values, 1):
            name = str(item.get("name", "")).strip()
            rank = str(item.get("rank", "")).strip()
            university = str(item.get("university", "")).strip()
            if not name:
                continue
            details = "، ".join(part for part in (f"رتبه {rank}" if rank else "", university) if part)
            lines.append(f"{index}. {name}" + (f" — {details}" if details else ""))
        return "\n".join(lines) if lines else "اطلاعات مشاوران هنوز ثبت نشده است."
    except FileNotFoundError:
        logger.warning(f"[consultants] {path} not found; consultant list is unavailable")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.warning(f"[consultants] Could not load {path}: {exc}; consultant list is unavailable")
    return "اطلاعات مشاوران در حال حاضر در دسترس نیست. لطفاً بعداً دوباره تلاش کنید."


def get_main_menu_keyboard():
    """Build the user menu from the central visibility registry."""
    rows = []
    row = []

    # The former "انتخاب رشته" entry is intentionally removed from the main UI.
    # The existing رشته‌ها Mini App is promoted directly to the main menu.
    if is_visible("introduction_fields"):
        # Use a normal text button so the handler can enforce visibility before
        # presenting the Mini App launch button (including for stale keyboards).
        row.append(KeyboardButton(MENU_ITEMS["introduction_fields"]["label"]))
    if is_visible("free_analysis") and feature_enabled("free_analysis_enabled"):
        row.append(KeyboardButton(MENU_ITEMS["free_analysis"]["label"]))
    if row:
        rows.append(row)

    row = []
    for item_id in ("anonymous_message", "consultation_plans"):
        if is_visible(item_id):
            row.append(KeyboardButton(MENU_ITEMS[item_id]["label"]))
    if row:
        rows.append(row)

    if is_visible("online_exam"):  # [exam-integration]
        rows.append([KeyboardButton(MENU_ITEMS["online_exam"]["label"])])
    if is_visible("support"):
        rows.append([KeyboardButton(MENU_ITEMS["support"]["label"])])

    return ReplyKeyboardMarkup(
        rows or [[KeyboardButton("منو در حال حاضر خالی است")]],
        resize_keyboard=True
    )


def get_consultation_plans_keyboard():
    rows = []
    plan_row = []
    for item_id in ("monthly_plan", "psychology_session", "analysis_session"):
        if is_visible(item_id):
            plan_row.append(KeyboardButton(MENU_ITEMS[item_id]["label"]))
    if plan_row:
        rows.append(plan_row)
    rows.append([KeyboardButton("بازگشت", api_kwargs={"style": "danger"})])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def build_menu_management_keyboard(category=None):
    """Build the admin menu-control UI from the live registry."""
    if category is None:
        rows = []
        for category_id, title in MENU_CATEGORIES.items():
            count = sum(1 for item in MENU_ITEMS.values() if item.get("category", "other") == category_id)
            rows.append([InlineKeyboardButton(f"{title} ({count})", callback_data=f"menu_cat:{category_id}")])
        rows.append([InlineKeyboardButton("کنترل قابلیت‌ها", callback_data="menu_cat:features")])
        rows.append([InlineKeyboardButton("🔒 قفل عضویت گروه و کانال", callback_data="menu_cat:membership")])
        rows.append([InlineKeyboardButton("🛟 لینک پشتیبانی", callback_data="menu_cat:support")])
        rows.append([InlineKeyboardButton("بازگشت به پنل مدیریت", callback_data="menu_admin_home")])
        return InlineKeyboardMarkup(rows)

    rows = []
    if category == "membership":
        for kind, title in MEMBERSHIP_KINDS.items():
            locked = membership_config()[kind]["locked"]
            state = "🟢 قفل روشن" if locked else "🔴 قفل خاموش"
            rows.append([InlineKeyboardButton(
                f"{state} | {title}", callback_data=f"member_toggle:{kind}")])
        for field, title in MEMBERSHIP_FIELD_TITLES.items():
            rows.append([
                InlineKeyboardButton(f"✏️ {title}", callback_data=f"member_set:{field}"),
                InlineKeyboardButton("پیش‌فرض (env)", callback_data=f"member_clear:{field}"),
            ])
    elif category == "support":
        rows.append([
            InlineKeyboardButton("✏️ تنظیم لینک پشتیبانی", callback_data="member_set:support_url"),
            InlineKeyboardButton("پیش‌فرض (env)", callback_data="member_clear:support_url"),
        ])
    elif category == "features":
        flags = (
            ("free_analysis_enabled", "طرح آنالیز و تماس رایگان"),
        )
        for flag, title in flags:
            enabled = feature_enabled(flag)
            state = "🟢 فعال" if enabled else "🔴 غیرفعال"
            action = "غیرفعال‌کردن" if enabled else "فعال‌کردن"
            rows.append([
                InlineKeyboardButton(f"{state} | {title}", callback_data=f"feature_toggle:{flag}"),
                InlineKeyboardButton(action, callback_data=f"feature_toggle:{flag}"),
            ])
    else:
        for item_id, item in MENU_ITEMS.items():
            if item.get("category", "other") != category:
                continue
            settings = load_settings()
            saved_state = settings["menu_visibility"].get(item_id, item["default"])
            effective_state = is_visible(item_id)
            if saved_state and not effective_state:
                state = "🟡 فعال؛ والد مخفی"
            else:
                state = "🟢 فعال" if saved_state else "🔴 مخفی"
            action = "مخفی‌کردن" if saved_state else "فعال‌کردن"
            rows.append([
                InlineKeyboardButton(f"{state} | {item['label']}", callback_data=f"menu_toggle:{item_id}"),
                InlineKeyboardButton(action, callback_data=f"menu_toggle:{item_id}"),
                InlineKeyboardButton("پیش‌فرض", callback_data=f"menu_reset:{item_id}"),
            ])

    rows.append([InlineKeyboardButton("⬅️ بازگشت به دسته‌ها", callback_data="menu_home")])
    return InlineKeyboardMarkup(rows)


MEMBERSHIP_FIELD_TITLES = {
    "group_id": "آیدی گروه",
    "group_url": "لینک گروه",
    "channel_id": "آیدی کانال",
    "channel_url": "لینک کانال",
    "support_url": "لینک پشتیبانی",
}


def support_status_text() -> str:
    source = "پنل" if "support_url" in load_settings()["membership"] else "env"
    value = get_support_url()
    return "\n".join([
        "🛟 لینک پشتیبانی", "",
        f"لینک فعلی: {value + f' ({source})' if value else 'تنظیم نشده'}", "",
        "• لینک باید کامل باشد، مثلاً https://t.me/username",
        "• «پیش‌فرض (env)» مقدار پنل را پاک می‌کند و SUPPORT_URL محیطی دوباره استفاده می‌شود.",
    ])


def membership_status_text() -> str:
    """Admin-facing summary of the effective lock configuration and where each value comes from."""
    override = load_settings()["membership"]
    config = membership_config()
    lines = ["🔒 قفل اجباری عضویت", ""]
    for kind, title in MEMBERSHIP_KINDS.items():
        cfg = config[kind]
        lines.append(f"{title}: {'🟢 روشن' if cfg['locked'] else '🔴 خاموش'}")
        for suffix, label in (("id", "آیدی"), ("url", "لینک")):
            source = "پنل" if f"{kind}_{suffix}" in override else "env"
            value = cfg[suffix] or "تنظیم نشده"
            lines.append(f"  {label}: {value} ({source})")
    lines += ["", "• قفل خاموش یعنی کاربران برای آن مقصد نیازی به عضویت ندارند.",
              "• ربات باید در گروه/کانال ادمین باشد.",
              "• «پیش‌فرض (env)» مقدار پنل را پاک می‌کند و متغیر محیطی دوباره استفاده می‌شود."]
    return "\n".join(lines)


async def show_menu_management(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("اجازه دسترسی ندارید.")
        return
    await update.message.reply_text(
        "⚙️ مدیریت منو و امکانات FormulaOne\n\n"
        "یک بخش را انتخاب کنید. وضعیت هر دکمه مستقل ذخیره می‌شود؛ مخفی‌کردن منوی مادر،"
        " زیرمنوها را نیز از دسترس خارج می‌کند و وضعیت مستقل آن‌ها حفظ می‌شود.",
        reply_markup=build_menu_management_keyboard()
    )


# ------------------ بک‌آپ خودکار و مقصد پیام‌ها (ادمین‌ها) ------------------
BACKUP_PANEL_BUTTON = "مدیریت بک‌آپ و مقصدها"
EXAM_ADMIN_BUTTON = "مدیریت آزمون‌ها 📝"  # [exam-integration]
BACKUP_INTERVAL_PRESETS = (15, 30, 60, 180, 360, 720, 1440)
DESTINATION_TITLES = {
    "backup_group_id": "گروه بک‌آپ",
    "messages_group_id": "گروه پیام‌های ناشناس",
    "single_session_group_id": "گروه طرح تک‌جلسه",
    "monthly_plan_group_id": "گروه طرح ماهانه",
}
DESTINATION_GETTERS = {
    "backup_group_id": lambda: get_backup_group_id(),
    "messages_group_id": lambda: get_messages_group_id(),
    "single_session_group_id": lambda: get_single_session_group_id(),
    "monthly_plan_group_id": lambda: get_monthly_plan_group_id(),
}

updates_ready = False       # تا پایان بازیابی هنگام روشن‌شدن، webhook آپدیتی را نمی‌پذیرد
backup_task = None
_backup_lock = None
_backup_retry_at = 0.0
_last_notified_error = ""


def _get_backup_lock():
    global _backup_lock
    if _backup_lock is None:
        _backup_lock = asyncio.Lock()  # در حلقهٔ ربات ساخته می‌شود
    return _backup_lock


def _destination_line(field: str, current: int) -> str:
    source = "پنل" if destination_override(field) else "env"
    return f"{current} ({source})" if current else "تنظیم نشده"


def backup_status_text() -> str:
    state = get_backup_state()
    interval = backup_interval_minutes()
    auto = feature_enabled("backup_auto_enabled")
    lines = [
        "💾 بک‌آپ خودکار دیتابیس",
        f"گروه بک‌آپ: {_destination_line('backup_group_id', get_backup_group_id())}",
        f"ارسال و پین خودکار: {'🟢 روشن' if auto else '🔴 خاموش'}",
        f"فاصلهٔ ارسال: هر {backup_manager.format_interval(interval)}",
    ]
    if state.get("last_sent_at"):
        pin_note = "پین شد ✅" if state.get("last_pinned_ok") else "پین نشد ⚠️"
        lines.append(f"آخرین بک‌آپ: {backup_manager.format_time(state['last_sent_at'])} — {pin_note}")
    else:
        lines.append("آخرین بک‌آپ: هنوز ارسال نشده")
    lines.append(
        f"بازیابی خودکار هنگام روشن‌شدن ربات: "
        f"{'🟢 روشن' if feature_enabled('backup_restore_on_start') else '🔴 خاموش'}"
    )
    if state.get("last_error"):
        lines.append(f"⚠️ خطای آخر: {state['last_error']}")
    if backup_manager.blocked_reason():
        lines.append(f"⛔ ارسال بک‌آپ جدید متوقف است: {backup_manager.blocked_reason()}")
    lines += [
        "",
        "📨 پیام‌های ناشناس",
        f"گروه مقصد: {_destination_line('messages_group_id', get_messages_group_id())}",
        "",
        "🛩 درخواست‌های مشاوره",
        f"گروه طرح تک‌جلسه: {_destination_line('single_session_group_id', get_single_session_group_id())}",
        f"گروه طرح ماهانه: {_destination_line('monthly_plan_group_id', get_monthly_plan_group_id())}",
        "",
        "• ربات باید در گروه بک‌آپ ادمین با دسترسی «پین پیام» باشد.",
        "• در گروه بک‌آپ پیام دیگری پین نکنید؛ بازیابی همیشه آخرین پیام پین‌شده را می‌خواند.",
        "• «پیش‌فرض (env)» مقدار پنل را پاک می‌کند و متغیر محیطی دوباره استفاده می‌شود.",
    ]
    return "\n".join(lines)


def build_backup_keyboard() -> InlineKeyboardMarkup:
    interval = backup_interval_minutes()
    auto = feature_enabled("backup_auto_enabled")
    restore = feature_enabled("backup_restore_on_start")
    presets = [
        InlineKeyboardButton(
            ("✅ " if minutes == interval else "") + backup_manager.format_interval(minutes),
            callback_data=f"bk_int:{minutes}",
        )
        for minutes in BACKUP_INTERVAL_PRESETS
    ]
    rows = [
        [InlineKeyboardButton(f"{'🟢' if auto else '🔴'} بک‌آپ خودکار | {'خاموش‌کردن' if auto else 'روشن‌کردن'}",
                              callback_data="bk_toggle:auto")],
        presets[:4],
        presets[4:],
        [InlineKeyboardButton("⏱ فاصلهٔ دلخواه (دقیقه)", callback_data="bk_int_custom")],
    ]
    for field, title in DESTINATION_TITLES.items():
        rows.append([
            InlineKeyboardButton(f"✏️ {title}", callback_data=f"bk_set:{field}"),
            InlineKeyboardButton("پیش‌فرض (env)", callback_data=f"bk_clear:{field}"),
        ])
    rows += [
        [InlineKeyboardButton("📤 ارسال بک‌آپ همین حالا", callback_data="bk_now"),
         InlineKeyboardButton("📥 بازیابی از آخرین پین", callback_data="bk_restore")],
        [InlineKeyboardButton("📂 آپلود فایل بک‌آپ", callback_data="bk_upload")],
        [InlineKeyboardButton("🔍 بررسی دسترسی ربات", callback_data="bk_check")],
        [InlineKeyboardButton(f"{'🟢' if restore else '🔴'} بازیابی هنگام روشن‌شدن | "
                              f"{'خاموش‌کردن' if restore else 'روشن‌کردن'}", callback_data="bk_toggle:restore")],
    ]
    return InlineKeyboardMarkup(rows)


async def show_backup_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("اجازه دسترسی ندارید.")
        return
    await update.message.reply_text(backup_status_text(), reply_markup=build_backup_keyboard())


async def notify_owner(text: str):
    if tg_app is None or not ADMIN_ID:
        return
    try:
        await tg_app.bot.send_message(chat_id=ADMIN_ID, text=text)
    except Exception as exc:  # noqa: BLE001 - مالک ممکن است ربات را Start نکرده باشد
        logger.warning(f"[backup] owner notification failed: {exc}")


async def run_backup_now(label: str):
    async with _get_backup_lock():
        return await backup_manager.send_backup(tg_app.bot, get_backup_group_id(), DB_FILE, DB_FILE, label=label,
                                                extras=full_backup.collect)


def describe_backup_outcome(outcome) -> str:
    if outcome.skipped == "no_group":
        return "❌ گروه بک‌آپ تنظیم نشده است."
    if outcome.skipped == "no_database":
        return "❌ فایل دیتابیس وجود ندارد."
    if outcome.skipped == "empty_database":
        return "❌ هنوز ثبت‌نامی نیست؛ بک‌آپ خودکار خالی ارسال نمی‌شود. «ارسال بک‌آپ همین حالا» را بزنید."
    if outcome.skipped == "blocked":
        return f"⛔ ارسال متوقف است: {outcome.error}\nابتدا «بازیابی از آخرین پین» را اجرا کنید."
    if not outcome.ok:
        return f"❌ {outcome.error}"
    if outcome.error:
        return f"⚠️ {outcome.error}"
    return f"✅ بک‌آپ ارسال و پین شد ({outcome.records} رکورد)."


def describe_restore_outcome(outcome) -> str:
    when = backup_manager.format_time(outcome.message_date.timestamp()) if outcome.message_date else "—"
    if outcome.status == "restored":
        copy_note = f"\nنسخهٔ قبلی: {os.path.basename(outcome.backup_copy)}" if outcome.backup_copy else ""
        return f"✅ دیتابیس از آخرین بک‌آپ پین‌شده بازیابی شد.\n🕒 زمان بک‌آپ: {when}\n📊 رکوردها: {outcome.records}{copy_note}"
    if outcome.status == "up_to_date":
        why = "محتوا یکسان است" if outcome.detail == "identical" else "دیتابیس فعلی تازه‌تر از بک‌آپ است"
        return f"ℹ️ نیازی به بازیابی نبود ({why})."
    return {
        "no_group": "❌ گروه بک‌آپ تنظیم نشده است.",
        "no_pinned": "❌ در گروه بک‌آپ هیچ پیام پین‌شده‌ای وجود ندارد.",
        "not_backup": f"❌ آخرین پیام پین‌شده فایل {DB_FILE} ارسال‌شده توسط خود ربات نیست.",
        "too_large": "❌ فایل بک‌آپ بزرگ‌تر از حد مجاز دانلود ربات (۲۰ مگابایت) است.",
        "invalid": f"❌ فایل پین‌شده دیتابیس معتبر نیست ({outcome.detail}).",
    }.get(outcome.status, f"❌ نتیجهٔ نامعلوم: {outcome.status}")


SENSITIVE_BACKUP_ONLY = "بازیابی، آپلود دیتابیس و روشن/خاموش کردن بک‌آپ فقط برای مالک یا مدیر ادمین‌ها مجاز است."


def restore_bundle(data: dict, *, include_admins: bool = True):
    """نوشتن بک‌آپ کامل: تنظیمات ربات و سپس دیتابیس."""
    data = dict(data)
    data.pop("_sig", None)
    if data.pop("_untrusted", False):
        include_admins = False  # بک‌آپ بدون امضا: فهرست ادمین‌ها، مقصدها و قفل عضویت دست نمی‌خورند
    full_backup.apply(data.pop(full_backup.KEY, {}), include_admins=include_admins)
    save_db_sync(data)
    broadcast.reset_user_cache()  # users.json ممکن است عوض شده باشد


async def restore_now(force: bool, include_admins: bool = True):
    async with _get_backup_lock():
        outcome = await backup_manager.restore_latest_pinned(
            tg_app.bot, get_backup_group_id(), DB_FILE, DB_FILE, read_uploaded_db,
            lambda data: restore_bundle(data, include_admins=include_admins), force=force,
            extras=full_backup.collect, extras_mtime=full_backup.newest_mtime
        )
    if outcome.status in ("restored", "up_to_date"):
        backup_manager.unblock_backups()
    return outcome


async def check_destinations(bot) -> str:
    """گزارش دسترسی ربات به گروه‌های تنظیم‌شده."""
    lines = []
    for field, title in DESTINATION_TITLES.items():
        chat_id = DESTINATION_GETTERS[field]()
        if not chat_id:
            lines.append(f"{title}: تنظیم نشده")
            continue
        try:
            chat = await bot.get_chat(chat_id)
            member = await bot.get_chat_member(chat_id, bot.id)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"{title}: ❌ ربات به این چت دسترسی ندارد ({exc})")
            continue
        status = getattr(member, "status", "")
        note = "✅"
        if field == "backup_group_id":
            if status not in ("administrator", "creator"):
                note = "⚠️ ربات ادمین نیست؛ پین کار نمی‌کند"
            elif getattr(member, "can_pin_messages", None) is False:
                note = "⚠️ دسترسی «پین پیام» داده نشده"
        lines.append(f"{title}: «{getattr(chat, 'title', None) or chat_id}» {note}")
    return "\n".join(lines)


async def backup_tick():
    """هر چند ثانیه صدا زده می‌شود؛ فقط وقتی فاصلهٔ تنظیم‌شده گذشته باشد بک‌آپ می‌فرستد."""
    global _backup_retry_at, _last_notified_error
    if tg_app is None or not feature_enabled("backup_auto_enabled") or not get_backup_group_id():
        return
    now = time.time()
    last_sent = get_backup_state().get("last_sent_at", 0)
    if now < last_sent + backup_interval_minutes() * 60 or now < _backup_retry_at:
        return
    outcome = await run_backup_now("خودکار")
    if not outcome.ok:
        _backup_retry_at = now + 300  # تلاش دوباره، نه هر ۳۰ ثانیه
    if outcome.error and outcome.skipped != "blocked" and outcome.error != _last_notified_error:
        _last_notified_error = outcome.error
        await notify_owner(f"⚠️ بک‌آپ خودکار: {outcome.error}")
    elif outcome.ok and not outcome.error:
        _last_notified_error = ""


async def startup_restore():
    """هنگام روشن‌شدن: آخرین بک‌آپ پین‌شده را می‌خواند و در صورت نیاز دیتابیس را بازیابی می‌کند. هرگز استثنا نمی‌دهد."""
    if not feature_enabled("backup_restore_on_start"):
        logger.info("[backup] restore on start is disabled")
        return
    chat_id = get_backup_group_id()
    if not chat_id:
        logger.info("[backup] no backup group configured; skipping restore on start")
        return
    outcome, last_error = None, None
    for attempt in range(3):
        try:
            outcome = await backup_manager.restore_latest_pinned(
                tg_app.bot, chat_id, DB_FILE, DB_FILE, read_uploaded_db, restore_bundle,
                    extras=full_backup.collect, extras_mtime=full_backup.newest_mtime
            )
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.error(f"[backup] restore attempt {attempt + 1} failed: {exc}")
            await asyncio.sleep(3 * (attempt + 1))
    if outcome is None:
        reason = f"بازیابی هنگام روشن‌شدن ناموفق بود: {last_error}"
        backup_manager.block_backups(reason)
        await notify_owner(
            f"⚠️ {reason}\n\nتا رفع مشکل بک‌آپ جدیدی پین نمی‌شود. گروه بک‌آپ و دسترسی ربات را بررسی کنید "
            f"و از «{BACKUP_PANEL_BUTTON}» گزینهٔ «بازیابی از آخرین پین» را بزنید.")
        return
    logger.info(f"[backup] restore on start: {outcome.status} (local database: {outcome.local_state})")
    if outcome.status == "restored":
        await notify_owner("♻️ ربات روشن شد.\n" + describe_restore_outcome(outcome))
    elif outcome.status in ("no_pinned", "not_backup", "invalid", "too_large") and outcome.local_state != "ok":
        state_text = {"missing": "وجود نداشت", "empty": "خالی بود", "unreadable": "خراب بود"}.get(outcome.local_state, "")
        extra = ""
        if outcome.status != "no_pinned":
            # پینی هست ولی قابل‌استفاده نیست؛ تا تصمیم مالک، بک‌آپ تازه‌ای (از دیتابیس خالی) جای آن را نمی‌گیرد.
            backup_manager.block_backups(describe_restore_outcome(outcome))
            extra = (f"\n\nتا رفع مشکل بک‌آپ جدیدی پین نمی‌شود. فایل بک‌آپ سالم را از «{BACKUP_PANEL_BUTTON}» "
                     "با دکمهٔ «آپلود فایل بک‌آپ» بفرستید.")
        await notify_owner(f"⚠️ هنگام روشن‌شدن دیتابیس {state_text} و بک‌آپ پین‌شدهٔ قابل‌استفاده‌ای پیدا نشد.\n"
                           + describe_restore_outcome(outcome) + extra)


async def handle_backup_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """کال‌بک‌های bk_* — ادمین‌ها."""
    query = update.callback_query
    admin_uid = query.from_user.id
    if not is_admin(admin_uid):
        await query.answer("شما اجازه دسترسی به این بخش را ندارید.", show_alert=True)
        return
    data = query.data

    async def refresh(note: str = ""):
        text = backup_status_text()
        if note:
            text = f"{note}\n\n{text}"
        await _safe_edit(query, text, build_backup_keyboard())

    try:
        if data == "bk_home":
            await query.answer()
            await refresh()
        elif data.startswith("bk_toggle:"):
            flag = {"auto": "backup_auto_enabled", "restore": "backup_restore_on_start"}.get(data.split(":", 1)[1])
            if not flag:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            if not can_manage_admins(admin_uid):
                await query.answer(SENSITIVE_BACKUP_ONLY, show_alert=True)
                return
            set_feature_flag(flag, not feature_enabled(flag))
            await query.answer("تنظیمات ذخیره شد.")
            await refresh()
        elif data.startswith("bk_int:"):
            minutes = set_backup_interval(data.split(":", 1)[1])
            await query.answer(f"فاصله روی {backup_manager.format_interval(minutes)} تنظیم شد.")
            await refresh()
        elif data == "bk_int_custom":
            await begin_admin_input(context, admin_uid, "awaiting_backup_input", "interval")
            await query.answer()
            await context.bot.send_message(
                chat_id=admin_uid,
                text=f"⏱ فاصلهٔ ارسال بک‌آپ را به «دقیقه» بفرستید (بین {BACKUP_INTERVAL_MIN} تا {BACKUP_INTERVAL_MAX}).\n"
                     "مثال: 90\nبرای انصراف «بازگشت» را بزنید.",
                reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
            )
        elif data.startswith("bk_set:"):
            field = data.split(":", 1)[1]
            if field not in DESTINATION_FIELDS:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            if not is_owner(admin_uid):
                await query.answer("تغییر مقصدها فقط برای مالک ربات مجاز است.", show_alert=True)
                return
            await begin_admin_input(context, admin_uid, "awaiting_backup_input", field)
            await query.answer()
            await context.bot.send_message(
                chat_id=admin_uid,
                text=f"✏️ آیدی عددی «{DESTINATION_TITLES[field]}» را بفرستید.\nمثال: -1001234567890\n"
                     "ربات باید عضو آن گروه باشد. برای انصراف «بازگشت» را بزنید.",
                reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
            )
        elif data.startswith("bk_clear:"):
            field = data.split(":", 1)[1]
            if field not in DESTINATION_FIELDS:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            if not is_owner(admin_uid):
                await query.answer("تغییر مقصدها فقط برای مالک ربات مجاز است.", show_alert=True)
                return
            set_destination(field, None)
            if field == "backup_group_id":
                backup_manager.unblock_backups()
            await query.answer("به مقدار env برگشت.")
            await refresh()
        elif data == "bk_now":
            await query.answer("در حال ارسال بک‌آپ…")
            try:
                note = describe_backup_outcome(await run_backup_now("دستی"))
            except Exception as exc:  # noqa: BLE001
                logger.error(f"Manual backup error: {exc}")
                note = f"❌ ارسال بک‌آپ ناموفق بود: {exc}"
            await refresh(note)
            await context.bot.send_message(chat_id=admin_uid, text=note)  # نتیجه حتماً دیده شود
        elif data == "bk_upload":
            if not can_manage_admins(admin_uid):
                await query.answer(SENSITIVE_BACKUP_ONLY, show_alert=True)
                return
            await begin_admin_input(context, admin_uid, "awaiting_backup_upload")
            await query.answer()
            await context.bot.send_message(
                chat_id=admin_uid,
                text="📂 فایل بک‌آپ (با پسوند ‎.json) را همین‌جا به صورت «فایل» بفرستید.\n"
                     "⚠️ بعد از ارسال، اگر فایل معتبر باشد، بلافاصله جایگزین دیتابیس فعلی می‌شود.\n"
                     "برای انصراف «بازگشت» را بزنید.",
                reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
            )
        elif data.startswith(("bk_upfile_yes", "bk_upfile_no")):
            action, _, token = data.partition(":")
            pending = context.user_data.get("pending_db_upload") or {}
            valid = (isinstance(pending, dict) and pending.get("token") == token
                     and time.time() - pending.get("at", 0) < 600)
            await query.answer()
            if not valid:
                await _safe_edit(query, "این درخواست منقضی شده یا مربوط به فایل دیگری است؛ فایل را دوباره بفرستید.", None)
                return
            context.user_data.pop("pending_db_upload", None)
            file_id = pending["file_id"]
            if action == "bk_upfile_yes" and not can_manage_admins(admin_uid):
                await _safe_edit(query, SENSITIVE_BACKUP_ONLY, None)
                return
            if action == "bk_upfile_no":
                await _safe_edit(query, "جایگزینی دیتابیس لغو شد.", None)
                return
            await _safe_edit(query, "⏳ در حال جایگزینی دیتابیس…", None)

            async def _reply(text, reply_markup=None):
                await context.bot.send_message(chat_id=admin_uid, text=text, reply_markup=reply_markup)

            await apply_db_upload(context, query.from_user, file_id, _reply)
        elif data == "bk_check":
            await query.answer("در حال بررسی…")
            await refresh(await check_destinations(context.bot))
        elif data in ("bk_restore", "bk_restore_yes") and not can_manage_admins(admin_uid):
            await query.answer(SENSITIVE_BACKUP_ONLY, show_alert=True)
        elif data == "bk_restore":
            await query.answer()
            await _safe_edit(
                query,
                "⚠️ دیتابیس فعلی با آخرین بک‌آپ پین‌شدهٔ گروه بک‌آپ جایگزین می‌شود.\n"
                "از نسخهٔ فعلی یک فایل .bak کنار دیتابیس نگه داشته می‌شود. ادامه می‌دهید؟",
                InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ بله، بازیابی کن", callback_data="bk_restore_yes"),
                    InlineKeyboardButton("انصراف", callback_data="bk_home"),
                ]]),
            )
        elif data == "bk_restore_yes":
            await query.answer("در حال بازیابی…")
            try:
                note = describe_restore_outcome(await restore_now(force=True, include_admins=is_owner(admin_uid)))
            except Exception as exc:  # noqa: BLE001
                logger.error(f"Manual restore error: {exc}")
                note = f"❌ بازیابی ناموفق بود: {exc}"
            await refresh(note)
        else:
            await query.answer("گزینه معتبر نیست.", show_alert=True)
    except ValueError:
        await query.answer("مقدار نامعتبر است.", show_alert=True)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Backup panel error: {exc}")
        await query.answer("انجام نشد؛ جزئیات در لاگ ثبت شد.", show_alert=True)


async def handle_backup_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    """ورودی متنی مالک پس از زدن «✏️»؛ True یعنی پیام مصرف شد."""
    field = context.user_data.get("awaiting_backup_input")
    u_id = update.effective_user.id
    if not field or not is_admin(u_id):
        return False
    if is_button_or_command(text):
        context.user_data.pop("awaiting_backup_input", None)
        if text == "بازگشت":
            await update.message.reply_text("تغییر لغو شد.", reply_markup=get_admin_keyboard(u_id))
            return True
        return False  # دکمهٔ دیگری زده شد؛ ورودی لغو و دکمه عادی پردازش می‌شود.
    if field != "interval" and not is_owner(u_id):
        context.user_data.pop("awaiting_backup_input", None)
        await update.message.reply_text("تغییر مقصدها فقط برای مالک ربات مجاز است.", reply_markup=get_admin_keyboard(u_id))
        return True
    try:
        if field == "interval":
            minutes = set_backup_interval(text)
            done = f"✅ فاصلهٔ ارسال روی هر {backup_manager.format_interval(minutes)} تنظیم شد."
        else:
            from menu_settings import normalize_chat_id
            new_id = normalize_chat_id(text)
            other = {"backup_group_id": get_messages_group_id(), "messages_group_id": get_backup_group_id()}.get(field)
            if new_id and other and new_id == other:
                await update.message.reply_text(
                    "گروه بک‌آپ و گروه پیام‌های ناشناس نباید یکی باشند (فایل‌های کاربران در گروه پیام‌ها کپی می‌شوند). "
                    "یک گروه جدا بفرستید یا «بازگشت» را بزنید.")
                return True
            set_destination(field, text)
            if field == "backup_group_id":
                backup_manager.unblock_backups()
            done = f"✅ {DESTINATION_TITLES[field]} ذخیره شد."
    except ValueError:
        hint = (f"یک عدد بین {BACKUP_INTERVAL_MIN} تا {BACKUP_INTERVAL_MAX}" if field == "interval"
                else "یک عدد صحیح (مثلاً -1001234567890)")
        await update.message.reply_text(f"مقدار نامعتبر است. لطفاً {hint} بفرستید، یا «بازگشت» را بزنید.")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Backup setting save error: {exc}")
        await update.message.reply_text("ذخیره تنظیمات انجام نشد.")
        return True
    context.user_data.pop("awaiting_backup_input", None)
    await update.message.reply_text(done, reply_markup=get_admin_keyboard(u_id))
    await update.message.reply_text(backup_status_text(), reply_markup=build_backup_keyboard())
    return True


def get_takhmin_menu_keyboard():
    rows = []
    if is_visible("taraz_tool") and WEBAPP_URL:
        rows.append([get_takhmin_keyboard_button()])
    rows.append([KeyboardButton("بازگشت", api_kwargs={"style": "danger"})])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def get_rank_menu1_keyboard():
    rows = []
    if is_visible("rank_tool"):
        rows.append([get_rank_keyboard_button()])
    rows.append([KeyboardButton("بازگشت", api_kwargs={"style": "danger"})])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def handle_takhmin_webapp_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        ok = await check_member(update, context)
        if not ok:
            return

    await takhmin_handle_webapp_data(update, context)


async def handle_rank_webapp_data(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        ok = await check_member(update, context)

        if not ok:
            return

    await rank_handle_webapp_data(update, context)


async def on_membership_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_member = update.chat_member
    locked = {kind: cfg for kind, cfg in membership_config().items() if cfg["locked"] and cfg["id"]}

    # فقط به گروه/کانال قفل‌شدهٔ خودمون توجه کن
    if chat_member.chat.id not in {cfg["id"] for cfg in locked.values()}:
        return

    user = chat_member.new_chat_member.user

    if user.is_bot:
        return

    old = chat_member.old_chat_member.status
    new = chat_member.new_chat_member.status

    # وقتی از left/kicked به member/administrator تغییر کرد
    if old in ("left", "kicked") and new in ("member", "administrator", "creator", "owner"):
        try:
            # چک کن ببین حالا در همهٔ مقصدهای قفل‌شده عضو هست یا نه
            remaining = []
            for kind, cfg in locked.items():
                member = await context.bot.get_chat_member(cfg["id"], user.id)
                ok = member.status in ("creator", "administrator", "member") or \
                    (member.status == "restricted" and member.is_member)
                if not ok:
                    remaining.append(MEMBERSHIP_KINDS[kind])

            if not remaining:
                await context.bot.send_message(
                    chat_id=user.id,
                    text=(
                        "خوش اومدی رفیق! 🎉\n"
                        "حالا می‌تونی دوباره روی همون دکمه بزنی "
                        "و از این بخش استفاده کنی."
                    )
                )
            else:
                await context.bot.send_message(
                    chat_id=user.id,
                    text=f"عضویتت ثبت شد. حالا فقط کافیه در {' و '.join(remaining)} هم عضو بشی."
                )
        except Exception as e:
            logger.error(f"membership update error: {e}")


async def restart_required(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    بررسی می‌کند کاربر در سشن فعلی ربات /start زده باشد.
    """
    if context.user_data.get("bot_session_id") == BOT_SESSION_ID:
        return False

    if update.message:
        await update.message.reply_text(
            "⚠️ ربات ری‌استارت شده است.\n\n"
            "لطفاً برای شروع مجدد، دستور /start را بزنید."
        )

    return True


def too_long_error(text: str):
    if len(text) > MAX_USER_TEXT:
        return f"متن ارسالی طولانی است ({len(text)} نویسه). لطفاً آن را کوتاه‌تر از {MAX_USER_TEXT} نویسه بفرستید."
    return None


def clear_user_flow(context: ContextTypes.DEFAULT_TYPE):
    """
    پاک‌کردن وضعیت موقت کاربر بدون حذف bot_session_id.
    """
    session_id = context.user_data.get("bot_session_id")

    context.user_data.clear()

    if session_id is not None:
        context.user_data["bot_session_id"] = session_id


# سقف متن ورودی کاربر؛ سرخط گزارش‌ها هم باید زیر سقف ۴۰۹۶ نویسهٔ تلگرام بماند.
MAX_USER_TEXT = 3500

ADMIN_INPUT_FLAGS = (
    "awaiting_backup_input", "awaiting_backup_upload", "awaiting_membership_input",
    "awaiting_message_input", "awaiting_admin_input",
)


def clear_admin_inputs(context: ContextTypes.DEFAULT_TYPE, *, keep_broadcast: bool = False):
    """همهٔ ورودی‌های در انتظار ادمین را لغو می‌کند تا دو ورودی هم‌زمان با هم قاطی نشوند."""
    for flag in ADMIN_INPUT_FLAGS:
        context.user_data.pop(flag, None)
    if not keep_broadcast:
        context.user_data.pop("bc", None)


async def begin_admin_input(context: ContextTypes.DEFAULT_TYPE, admin_id: int, flag: str, value=True):
    """شروع یک ورودی تازهٔ ادمین: پاسخ ناشناس در انتظار و ورودی‌های دیگر لغو می‌شوند."""
    await release_reply(context.bot, admin_id)
    clear_admin_inputs(context)
    context.user_data[flag] = value


# محدودیت سرعت پیام ناشناس برای هر کاربر (جلوگیری از سیل پیام در گروه و رشد بی‌حد فایل)
ANON_MIN_GAP = 20          # ثانیه
ANON_PER_DAY = 30
ANON_RATE_MESSAGE = "تعداد پیام‌های ناشناس شما زیاد است؛ کمی بعد دوباره تلاش کنید."
_anon_times: dict = {}


def anon_rate_ok(user_id: int) -> bool:
    now = time.time()
    if len(_anon_times) > 50000:
        for k in [k for k, v in _anon_times.items() if not v or now - v[-1] > 86400]:
            _anon_times.pop(k, None)
    hist = [t for t in _anon_times.get(user_id, []) if now - t < 86400]
    if (hist and now - hist[-1] < ANON_MIN_GAP) or len(hist) >= ANON_PER_DAY:
        _anon_times[user_id] = hist
        return False
    _anon_times[user_id] = hist + [now]
    return True


def anon_rate_refund(user_id: int) -> None:
    """ارسال ناموفق نباید از سهمیهٔ کاربر کم کند؛ وگرنه تلاش دوباره‌ای که خود ربات پیشنهاد می‌دهد رد می‌شود."""
    hist = _anon_times.get(user_id)
    if hist:
        hist.pop()


# سقف ثبت درخواست برای هر کاربر (ثبت دوباره مجاز است، ولی نه سیل درخواست که دیتابیس را از ۲۰ مگابایت بک‌آپ رد کند)
FORM_PER_HOUR = 6
FORM_PER_DAY = 15
FORM_RATE_MESSAGE = "تعداد درخواست‌های ثبت‌شدهٔ شما در این مدت زیاد است؛ لطفاً بعداً دوباره تلاش کنید یا با پشتیبانی تماس بگیرید."
_form_times: dict = {}


def form_rate_ok(user_id: int) -> bool:
    now = time.time()
    hist = [t for t in _form_times.get(user_id, []) if now - t < 86400]
    if len(hist) >= FORM_PER_DAY or sum(1 for t in hist if now - t < 3600) >= FORM_PER_HOUR:
        _form_times[user_id] = hist
        return False
    _form_times[user_id] = hist + [now]
    return True


def form_rate_refund(user_id: int) -> None:
    """ثبت ناموفق (خطای ذخیره) از سقف ساعتی و روزانهٔ کاربر کم نمی‌شود."""
    hist = _form_times.get(user_id)
    if hist:
        hist.pop()


DUPLICATE_MESSAGE = (
    "شما قبلاً برای این طرح درخواست ثبت کرده‌اید و در حال پیگیری است. "
    "برای تغییر آن از «ارتباط با پشتیبانی» استفاده کنید."
)

ADMIN_PANEL_BUTTONS = (
    "مدیریت منو و امکانات",
    "دانش آموزان طرح ماهانه",
    "دانش آموزان تک‌جلسه روانشناسی",
    "دانش آموزان تک‌جلسه آنالیز",
    "دانش آموزان طرح تماس رایگان و آنالیز تخصصی",
    "دانش آموزان طرح تک جلسه",
    "تنظیم پیام دکمه‌ها",
    "📢 پیام همگانی",
    "مدیریت ادمین‌ها",
    BACKUP_PANEL_BUTTON,
    EXAM_ADMIN_BUTTON,
    admin_guide.BUTTON,
)
# دکمه‌هایی که فقط مالک و ادمین‌های مجاز می‌بینند.
ADMIN_MANAGER_BUTTONS = ("مدیریت ادمین‌ها",)
NO_ADMIN_MGMT_ACCESS = "فقط مالک ربات یا ادمین مجاز به این بخش دسترسی دارد."


def is_button_or_command(text: str) -> bool:
    """متن دکمه/دستور است و نباید به‌عنوان پاسخ ناشناس ارسال شود."""
    if text.startswith("/") or text in ADMIN_PANEL_BUTTONS:
        return True
    if text in ("بازگشت", "ثبت اطلاعات", "ارسال پیام ناشناس📨", "طرح تک جلسه🛩", "منو در حال حاضر خالی است",
                "لغو پاسخ", MESSAGES_DONE_BUTTON):
        return True
    if any(text == item["label"] for item in MENU_ITEMS.values()):
        return True
    if any(text == plan["name"] for plan in SESSION_PLANS.values()):
        return True
    return any(text == v["name"] for v in MONTHLY_PLANS.values())


async def handle_other_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update.effective_user.id):
        await release_reply(context.bot, update.effective_user.id)
    await restart_required(update, context)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if await restart_required(update, context):
        return

    text = update.message.text.strip()
    user = update.effective_user
    u_id = user.id
    username = f"@{user.username}" if user.username else "بدون یوزرنیم"

    # هر متن یا دکمه‌ای، انتظار برای فایل بک‌آپ را لغو می‌کند.
    context.user_data.pop("awaiting_backup_upload", None)

    # پیش‌نویس پیام همگانی پیش از بقیهٔ ورودی‌ها
    if await handle_broadcast_text(update, context, text):
        return

    # پاسخ ادمین به پیام ناشناس؛ مقصد فقط از رکورد داخلی معتبر خوانده می‌شود.
    if is_admin(u_id):
        if text == "لغو پاسخ":
            await release_reply(context.bot, u_id)
            await update.message.reply_text("عملیات پاسخ لغو شد.", reply_markup=get_admin_keyboard(u_id))
            return
        pending_id = anon_store.get_pending_reply(u_id)
        if pending_id and (anon_store.get_message(pending_id) or {}).get("mode") == "group":
            pending_id = None  # پاسخ این پیام در گروه نوشته می‌شود
        if pending_id and (is_button_or_command(text) or text in (BC_SEND, BC_UNDO, BC_CANCEL)):
            # پاسخ در انتظار لغو می‌شود و متن دکمه مسیر عادی خودش را طی می‌کند.
            await release_reply(context.bot, u_id)
            pending_id = None
        if pending_id:
            record = anon_store.get_message(pending_id)
            if not record or record.get("status") != "sent":
                await release_reply(context.bot, u_id)
                await update.message.reply_text("پیام موردنظر پیدا نشد یا دیگر قابل پاسخ نیست.")
                return
            if await deliver_reply(context.bot, user, pending_id, "bot", text=text):
                await update.message.reply_text("✅ پاسخ با موفقیت برای فرستنده ارسال شد.", reply_markup=get_admin_keyboard(u_id))
            else:
                await update.message.reply_text("❌ ارسال پاسخ ناموفق بود. مقصد ممکن است ربات را Start نکرده یا مسدود کرده باشد؛ می‌توانید دوباره تلاش کنید یا «لغو پاسخ» را بزنید.")
            return

    # ورود مقدار جدید برای بک‌آپ / مقصد پیام‌ها (فقط مالک، پس از زدن دکمهٔ ✏️ در پنل)
    if context.user_data.get("awaiting_backup_input") and await handle_backup_text_input(update, context, text):
        return

    # ورود مقدار جدید برای قفل عضویت (پس از زدن دکمهٔ ✏️ در پنل)
    if is_admin(u_id) and context.user_data.get("awaiting_membership_input"):
        field = context.user_data["awaiting_membership_input"]
        if is_button_or_command(text):
            context.user_data.pop("awaiting_membership_input", None)
            if text == "بازگشت":
                await update.message.reply_text("تغییر لغو شد.", reply_markup=get_admin_keyboard(u_id))
                return
            # دکمهٔ دیگری زده شد؛ ورودی لغو و دکمه عادی پردازش می‌شود.
        else:
            try:
                set_membership_value(field, text)
            except ValueError:
                hint = "یک عدد صحیح (مثلاً -1001234567890)" if field.endswith("_id") \
                    else "یک لینک کامل که با https:// شروع شود"
                await update.message.reply_text(f"مقدار نامعتبر است. لطفاً {hint} بفرستید، یا «بازگشت» را بزنید.")
                return
            except Exception as exc:
                logger.error(f"Membership setting save error: {exc}")
                await update.message.reply_text("ذخیره تنظیمات انجام نشد.")
                return
            context.user_data.pop("awaiting_membership_input", None)
            await update.message.reply_text(
                f"✅ {MEMBERSHIP_FIELD_TITLES[field]} ذخیره شد.", reply_markup=get_admin_keyboard(u_id))
            if field == "support_url":
                await update.message.reply_text(
                    support_status_text(), reply_markup=build_menu_management_keyboard("support"))
            else:
                await update.message.reply_text(
                    membership_status_text(), reply_markup=build_menu_management_keyboard("membership"))
            return

    # Server-side enforcement: old ReplyKeyboard labels cannot bypass visibility.
    label_to_id = {item["label"]: item_id for item_id, item in MENU_ITEMS.items()}
    requested_item = label_to_id.get(text)
    if requested_item and not is_visible(requested_item):
        await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
        return

    # ورود متن پیام‌های یک دکمه (هر ادمین، پس از زدن «ویرایش» یا «افزودن پیام»)
    if is_admin(u_id) and context.user_data.get("awaiting_message_input"):
        if await handle_message_text_input(update, context, text):
            return

    # ورود شناسهٔ ادمین جدید (فقط مالک، پس از زدن «➕ افزودن ادمین»)
    if context.user_data.get("awaiting_admin_input") and not can_manage_admins(u_id):
        context.user_data.pop("awaiting_admin_input", None)  # دسترسی گرفته شده است
    if context.user_data.get("awaiting_admin_input"):
        if is_button_or_command(text):
            context.user_data.pop("awaiting_admin_input", None)
            if text == "بازگشت":
                await update.message.reply_text("افزودن ادمین لغو شد.", reply_markup=get_admin_keyboard(u_id))
                return
            # دکمهٔ دیگری زده شد؛ ورودی لغو و دکمه عادی پردازش می‌شود.
        else:
            await add_admin_from_message(update, context, text)
            return

    # -------------------------
    # ادمین - منوی اصلی
    # -------------------------
    if is_admin(u_id):
        if text == "تنظیم پیام دکمه‌ها":
            list_text, markup = build_messages_list()
            await update.message.reply_text(list_text, reply_markup=markup)
            return
        if text == "مدیریت ادمین‌ها":
            if not can_manage_admins(u_id):
                await update.message.reply_text(NO_ADMIN_MGMT_ACCESS, reply_markup=get_admin_keyboard(u_id))
                return
            view_text, markup = build_admins_view(u_id)
            await update.message.reply_text(view_text, reply_markup=markup)
            return
        if text == BROADCAST_BUTTON:
            await release_reply(context.bot, u_id)
            for key in ("awaiting_membership_input", "awaiting_message_input",
                        "awaiting_admin_input", "awaiting_backup_input"):
                context.user_data.pop(key, None)
            await show_broadcast_menu(update, context)
            return
        if text == "مدیریت منو و امکانات":
            await show_menu_management(update, context)
            return
        if text == admin_guide.BUTTON:
            for part in admin_guide.messages():
                await update.message.reply_text(part)
            return
        if text == EXAM_ADMIN_BUTTON:  # [exam-integration]
            await show_exam_admin(update, context)
            return
        if text == BACKUP_PANEL_BUTTON:
            await show_backup_panel(update, context)
            return
        if text == "دانش آموزان طرح ماهانه":
            await show_admin_panel(update, "monthly_plan", "طرح ماهانه 🛫")
            return

        if text == "دانش آموزان طرح تماس رایگان و آنالیز تخصصی":
            await show_admin_panel(update, "free_analysis", "طرح تماس رایگان")
            return
        if text == "دانش آموزان طرح تک جلسه":
            await show_admin_panel(update, "single_session", "طرح تک جلسه قدیمی")
            return
        if text == "دانش آموزان تک‌جلسه روانشناسی":
            await show_admin_panel(update, "psychology_session", "تک‌جلسه روانشناسی تحصیلی")
            return
        if text == "دانش آموزان تک‌جلسه آنالیز":
            await show_admin_panel(update, "analysis_session", "تک‌جلسه آنالیز تخصصی")
            return

    # -------------------------
    # بازگشت به صفحه اصلی (بررسی سراسری بازگشت)
    # -------------------------
    if text == "بازگشت":
        if is_admin(u_id):
            await release_reply(context.bot, u_id)
        clear_user_flow(context)
        kb = keyboard_for(u_id)

        await send_msg(update, "back_home",
            reply_markup=kb)
        return

    # معرفی رشته‌ها اکنون مستقیماً از منوی اصلی Mini App را باز می‌کند.
    if text == MENU_ITEMS["introduction_fields"]["label"]:
        if not is_visible("introduction_fields"):
            await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
            return
        if not BASE_URL.startswith("https://"):
            await update.message.reply_text("این بخش هنوز توسط مدیر تنظیم نشده است.", reply_markup=get_main_menu_keyboard())
            return
        launch_url = f"{BASE_URL}/reshteh"
        await send_msg(update, "intro_fields",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("ورود به معرفی رشته‌ها 📚", web_app=WebAppInfo(url=launch_url))]]))
        return

    if text == MENU_ITEMS["online_exam"]["label"]:  # [exam-integration]
        await open_online_exam(update, context)
        return

    # دکمه قدیمی انتخاب رشته دیگر در منوی اصلی ارائه نمی‌شود.
    if text == MENU_ITEMS["field_selection"]["label"]:
        await update.message.reply_text("منوی انتخاب رشته به‌روزرسانی شده است. از گزینه «معرفی رشته‌ها 📚» استفاده کن.", reply_markup=get_main_menu_keyboard())
        return

    # -------------------------
    # پیام ناشناس
    # -------------------------
    if text == "ارسال پیام ناشناس📨":
        clear_user_flow(context)
        context.user_data["waiting_for_anonymous_message"] = True

        anonymous_kb = ReplyKeyboardMarkup(
            [[KeyboardButton("بازگشت", api_kwargs={"style": "danger"})]],
            resize_keyboard=True
        )

        await send_msg(update, "anonymous_prompt",
            reply_markup=anonymous_kb)
        return

    # -------------------------
    # دریافت پیام ناشناس و ارسال به گروه messages
    # -------------------------
    if context.user_data.get("waiting_for_anonymous_message") and (
            is_button_or_command(text) or text in (BC_SEND, BC_UNDO, BC_CANCEL)):
        # دکمه یا دستور پیام ناشناس نیست؛ حالت لغو و دکمه مسیر عادی خودش را طی می‌کند.
        clear_user_flow(context)
    if context.user_data.get("waiting_for_anonymous_message"):
        if not is_visible("anonymous_message"):
            clear_user_flow(context)
            await update.message.reply_text("ارسال پیام ناشناس در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
            return
        if len(text) > MAX_USER_TEXT:
            await update.message.reply_text(
                f"متن پیام طولانی است ({len(text)} نویسه). لطفاً آن را کوتاه‌تر از {MAX_USER_TEXT} نویسه بفرستید "
                "یا در چند پیام جدا.")
            return

        if not anon_rate_ok(u_id):
            await update.message.reply_text(ANON_RATE_MESSAGE)
            return
        message_id = anon_store.create_message(u_id)
        try:
            messages_group = get_messages_group_id()
            if not messages_group:
                raise RuntimeError("MESSAGES_GROUP_ID is not configured")
            sent = await context.bot.send_message(
                chat_id=messages_group,
                text=f"#پیام_ناشناس\nشناسه داخلی: {message_id[:12]}\n\n{text}",
                reply_markup=anon_keyboard(message_id)
            )
            anon_store.update_delivery(message_id, messages_group, sent.message_id)
            clear_user_flow(context)  # فقط پس از ارسال موفق؛ وگرنه تلاش دوباره بی‌پاسخ می‌ماند

            await send_msg(update, "anonymous_sent",
                reply_markup=get_main_menu_keyboard())
            await update.message.reply_text(
                "اگر پشیمان شدی می‌توانی پیامت را حذف کنی:", reply_markup=sender_delete_keyboard(message_id))

        except Exception as e:
            anon_store.delete_message(message_id)
            anon_rate_refund(u_id)
            logger.error(f"Anonymous message error: {e}")

            await update.message.reply_text(
                "❌ ارسال پیام با خطا مواجه شد. همین‌جا دوباره بفرستید یا «بازگشت» را بزنید."
            )

        return

    # -------------------------
    # ورود به بخش تخمین تراز
    # ابتدا check_member اجرا می‌شود،
    # سپس دکمه WebApp نمایش داده می‌شود.
    # -------------------------
    if text == "تخمین تراز 1405 📊":
        if not is_visible("taraz_tool"):
            await update.message.reply_text("این ابزار در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        if not WEBAPP_URL:
            await update.message.reply_text("این ابزار هنوز توسط مدیر تنظیم نشده است.")
            return

        await send_msg(update, "taraz_prompt",
            reply_markup=get_takhmin_menu_keyboard())
        return

    if text == "تخمین رتبه کنکور ۱۴۰۵ 🔥":
        if not is_visible("rank_tool"):
            await update.message.reply_text("این ابزار در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        if not BASE_URL.startswith("https://"):
            await update.message.reply_text("این ابزار هنوز توسط مدیر تنظیم نشده است.", reply_markup=get_main_menu_keyboard())
            return

        await send_msg(update, "rank_prompt",
            reply_markup=get_rank_menu1_keyboard())
        return

    # -------------------------
    # منوی طرح های مشاوره
    # -------------------------
    if text == MENU_ITEMS["consultation_plans"]["label"]:
        if not is_visible("consultation_plans"):
            await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return

        await send_msg(update, "consultation_menu",
            reply_markup=get_consultation_plans_keyboard())
        return
    # -------------------------
    # انتخاب طرح
    # -------------------------
    if text == MENU_ITEMS["free_analysis"]["label"]:
        if not is_visible("free_analysis") or not feature_enabled("free_analysis_enabled"):
            await update.message.reply_text("این خدمت در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        clear_user_flow(context)  # یک flow ثبت‌نام در هر لحظه
        context.user_data["waiting_for_free_analysis_details"] = True
        await send_msg(update, "free_analysis_form",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True))
        return

    if text == MENU_ITEMS["monthly_plan"]["label"]:
        if not is_visible("monthly_plan"):
            await send_msg(update, "section_unavailable", reply_markup=get_consultation_plans_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        if MONTHLY_INTRO_VIDEO_FILE_ID:
            try:
                await update.message.reply_video(video=MONTHLY_INTRO_VIDEO_FILE_ID)
            except Exception as exc:
                logger.error(f"[monthly] Intro video could not be sent: {exc}")
        await send_msg(update, "monthly_intro", values=dict(consultants=load_consultants_text()))
        monthly_item_ids = {
            "start": "monthly_start",
            "pitstop": "monthly_pitstop",
            "pole_position": "monthly_pole_position",
        }
        rows = [
            [v["name"]]
            for key, v in MONTHLY_PLANS.items()
            if is_visible(monthly_item_ids[key])
        ]
        rows.append(["بازگشت"])
        await send_msg(update, "monthly_choose",
            reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True))
        return

    monthly_choice = next((k for k, v in MONTHLY_PLANS.items()
                           if text == v["name"]), None)
    if monthly_choice:
        monthly_item_ids = {
            "start": "monthly_start",
            "pitstop": "monthly_pitstop",
            "pole_position": "monthly_pole_position",
        }
        if not is_visible("monthly_plan") or not is_visible(monthly_item_ids[monthly_choice]):
            await send_msg(update, "section_unavailable", reply_markup=get_consultation_plans_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        selected = MONTHLY_PLANS[monthly_choice]
        clear_user_flow(context)  # یک flow ثبت‌نام در هر لحظه
        context.user_data["consultation_registration"] = {
            "category": "monthly_plan", "plan_name": selected["name"],
            "price": selected["price"], "visibility": ["monthly_plan", monthly_item_ids[monthly_choice]],
        }
        context.user_data["waiting_for_consultation_details"] = True
        await send_msg(update, "monthly_form", values=dict(plan=selected['name'], price=f"{selected['price']:,}"),
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True))
        return

    if text in (SESSION_PLANS["psychology_session"]["name"], SESSION_PLANS["analysis_session"]["name"]):
        session_key = "psychology_session" if text == SESSION_PLANS["psychology_session"]["name"] else "analysis_session"
        if not is_visible(session_key):
            await send_msg(update, "section_unavailable", reply_markup=get_consultation_plans_keyboard())
            return
        if not is_admin(u_id) and not await check_member(update, context):
            return
        category = session_key
        selected = SESSION_PLANS[category]
        clear_user_flow(context)  # یک flow ثبت‌نام در هر لحظه
        context.user_data["consultation_registration"] = {
            "category": category, "plan_name": selected["name"],
            "price": selected["price"], "visibility": [session_key],
        }
        context.user_data["waiting_for_consultation_details"] = True
        form_key = f"session_form_{'psychology' if category == 'psychology_session' else 'analysis'}"
        await send_msg(update, form_key, values=dict(plan=selected['name'], price=f"{selected['price']:,}"),
            # متن پیش‌فرض HTML دارد؛ متن ویرایش‌شدهٔ ادمین همیشه ساده ارسال می‌شود.
            parse_mode=None if msgs.is_custom(form_key) else "HTML",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True))
        return

    if text == MENU_ITEMS["support"]["label"]:
        if not is_visible("support"):
            await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
        elif get_support_url():
            await send_msg(update, "support_prompt", last_only=True,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("ارتباط با پشتیبانی", url=get_support_url())]]))
        else:
            await update.message.reply_text("لینک پشتیبانی هنوز توسط مدیر تنظیم نشده است.")
        return
    
    # =====================================================
    # انتخاب رشته
    # =====================================================
    
    if text == MENU_ITEMS["field_selection"]["label"]:
    
        await handle_selection_menu(
            update,
            context
        )
    
        return
    
    
    # =====================================================
    # طرح های انتخاب رشته
    # =====================================================
    
    if text == MENU_ITEMS["selection_plans"]["label"]:
        if not is_visible("selection_plans"):
            await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
            return
    
        await handle_selection_plans(
            update,
            context
        )
    
        return
        
    if text == "طرح تک جلسه🛩":
        if not is_visible("single_session"):
            await update.message.reply_text("این گزینه قدیمی غیرفعال است.", reply_markup=get_consultation_plans_keyboard())
            return
        await update.message.reply_text(
            "لطفاً نوع جلسه را انتخاب کنید:",
            reply_markup=ReplyKeyboardMarkup(
                [[SESSION_PLANS["psychology_session"]["name"]],
                 [SESSION_PLANS["analysis_session"]["name"]], ["بازگشت"]],
                resize_keyboard=True
            )
        )
        return

    # ثبت درخواست طرح آنالیز و تماس رایگان؛ هم منو و هم مسیر ثبت‌نام با Flag کنترل می‌شوند.
    if context.user_data.get("waiting_for_free_analysis_details"):
        if text == "بازگشت":
            context.user_data.pop("waiting_for_free_analysis_details", None)
            await update.message.reply_text("ثبت درخواست لغو شد.", reply_markup=get_main_menu_keyboard())
            return
        if not feature_enabled("free_analysis_enabled") or not is_visible("free_analysis"):
            context.user_data.pop("waiting_for_free_analysis_details", None)
            await update.message.reply_text("این خدمت در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
            return
        error = form_error(text) or too_long_error(text)
        if error:
            await update.message.reply_text(error)
            return
        full_name = extract_full_name(text)
        if not full_name:
            await update.message.reply_text("لطفاً نام و نام خانوادگی را نیز در فرم وارد کنید.")
            return
        # پرچم پیش از اولین await برداشته می‌شود تا ارسال دوباره، ثبت تکراری نسازد.
        context.user_data.pop("waiting_for_free_analysis_details", None)
        if not form_rate_ok(u_id):
            await update.message.reply_text(FORM_RATE_MESSAGE, reply_markup=get_main_menu_keyboard())
            return
        try:
            db = normalize_database(load_db())
            row = build_registration(
                user_id=u_id, username=username, name=full_name, details=text,
                category="free_analysis", plan_name="طرح آنالیز و تماس", price=None
            )
            row["status"] = "new"  # مقدار قدیمی این دسته برای سازگاری با پنل ادمین حفظ می‌شود
            db["free_analysis"].append(row)
            await save_db_and_backup(db)
        except Exception as exc:
            logger.error(f"[free_analysis] registration error: {exc}")
            form_rate_refund(u_id)
            context.user_data["waiting_for_free_analysis_details"] = True
            await update.message.reply_text("ثبت درخواست با خطا مواجه شد. لطفاً کمی بعد دوباره تلاش کنید.")
            return
        await send_msg(update, "free_analysis_saved", reply_markup=get_main_menu_keyboard())
        if TARH3_GROUP_ID:
            try:
                await context.bot.send_message(chat_id=TARH3_GROUP_ID, text=(
                    f"درخواست جدید طرح آنالیز و تماس\nنام: {full_name}\nآیدی: {u_id}\n"
                    f"یوزرنیم: {username}\n\nاطلاعات:\n{text}"
                ))
            except Exception as exc:
                logger.error(f"[free_analysis] Admin report failed: {exc}")
        else:
            logger.warning("[free_analysis] TARH3_GROUP_ID is not configured")
        return

    # ثبت‌نام جدید طرح‌های مشاوره (سه دسته مستقل)
    if context.user_data.get("waiting_for_consultation_details"):
        if text == "بازگشت":
            context.user_data.pop("waiting_for_consultation_details", None)
            context.user_data.pop("consultation_registration", None)
            await update.message.reply_text("ثبت درخواست لغو شد.", reply_markup=get_main_menu_keyboard())
            return
        selected = context.user_data.get("consultation_registration") or {}
        if not selected or not all(is_visible(item) for item in selected.get("visibility", [])):
            # طرح در این فاصله پنهان شده یا وضعیت ناقص است
            clear_user_flow(context)
            await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
            return
        error = form_error(text) or too_long_error(text)
        if error:
            await update.message.reply_text(error)
            return
        full_name = extract_full_name(text)
        if not full_name:
            await update.message.reply_text("نام و نام خانوادگی در پیام شما مشخص نیست. لطفاً اطلاعات را دوباره با نام کامل ارسال کنید.")
            return
        # پرچم پیش از اولین await برداشته می‌شود تا ارسال دوباره، ثبت تکراری نسازد.
        context.user_data.pop("waiting_for_consultation_details", None)
        context.user_data.pop("consultation_registration", None)
        if not form_rate_ok(u_id):
            await update.message.reply_text(FORM_RATE_MESSAGE, reply_markup=get_main_menu_keyboard())
            return
        try:
            entry = build_registration(
                user_id=u_id, username=username, name=full_name, details=text,
                category=selected["category"], plan_name=selected["plan_name"],
                price=selected["price"]
            )
            db = normalize_database(load_db())
            db[selected["category"]].append(entry)
            await save_db_and_backup(db)
        except Exception as exc:
            logger.error(f"Consultation registration error: {exc}")
            form_rate_refund(u_id)
            context.user_data["waiting_for_consultation_details"] = True
            context.user_data["consultation_registration"] = selected
            await update.message.reply_text("ثبت درخواست با خطا مواجه شد. لطفاً کمی بعد دوباره تلاش کنید.")
            return
        category_titles = {
            "monthly_plan": "طرح ماهانه",
            "psychology_session": "تک‌جلسه روانشناسی تحصیلی",
            "analysis_session": "تک‌جلسه آنالیز تخصصی",
        }
        report = (
            f"🆕 درخواست مشاوره جدید\n"
            f"نوع خدمت: {category_titles[selected['category']]}\n"
            f"طرح: {selected['plan_name']}\n"
            f"هزینه اعلام‌شده: {selected['price']:,} تومان\n"
            f"وضعیت: در انتظار پیگیری (پرداخت تأیید نشده)\n"
            f"شناسه درخواست: {entry['registration_id']}\n\n"
            f"نام: {entry['name']}\nیوزرنیم: {username}\nآیدی تلگرام: {u_id}\n\n"
            f"اطلاعات ارسالی:\n{text}"
        )
        try:
            target_group = (
                get_monthly_plan_group_id()
                if selected["category"] == "monthly_plan"
                else get_single_session_group_id()
            )
            if not target_group:
                raise RuntimeError("هیچ مقصد گزارش مدیریتی تنظیم نشده است")
            await context.bot.send_message(chat_id=target_group, text=report)
        except Exception as exc:
            # درخواست در دیتابیس ذخیره شده است؛ شکست گزارش نباید ثبت را حذف کند.
            logger.error(f"Consultation admin report error: {exc}")
            await update.message.reply_text("درخواست شما ذخیره شد، اما ارسال گزارش مدیریتی ناموفق بود. تیم پشتیبانی باید آن را از پنل بررسی کند.", reply_markup=get_main_menu_keyboard())
        else:
            await send_msg(update, "consultation_saved", values=dict(plan=selected['plan_name']),
                reply_markup=get_main_menu_keyboard())
        return


# ------------------ پیام ناشناس: دکمه‌ها، وضعیت، پاسخ و حذف ------------------
ANON_WHERE = {"group": "در گروه", "bot": "در ربات"}


def _anon_button(label, action, message_id):
    return InlineKeyboardButton(label, callback_data=f"anon_{action}:{message_id}")


def anon_keyboard(message_id: str):
    """دکمه‌های زیر پیام ناشناس در گروه؛ وضعیت هم همین‌جا نمایش داده می‌شود."""
    record = anon_store.get_message(message_id) or {}
    b = lambda label, action: _anon_button(label, action, message_id)
    status = record.get("status")
    delete = [b("🗑 حذف پیام", "gdel")]
    if status == "deleted":
        return InlineKeyboardMarkup([[b("🗑 این پیام حذف شده است", "info")]])
    if status == "replied":
        gone = record.get("reply_deleted")
        rows = [[b("✅ پاسخ داده شد" + (" (پاسخ حذف شد)" if gone else ""), "info")],
                [b(f"👤 {record.get('replied_name', '—')} | 📍 {ANON_WHERE.get(record.get('replied_where'), '—')}", "info")]]
        rows.append(delete if gone else [b("↩️ حذف پاسخ", "adel")] + delete)
        return InlineKeyboardMarkup(rows)
    choose = [b("💬 پاسخ همینجا", "here"), b("🤖 پاسخ در ربات", "reply")]
    if anon_store.reply_holder(message_id):
        hint = "روی این پیام Reply کنید" if record.get("mode") == "group" else "در ربات"
        return InlineKeyboardMarkup([
            [b(f"✍️ در حال پاسخ: {record.get('holder_name', '—')}", "info")],
            [b(f"📍 {hint}", "info")], choose, [b("❌ لغو پاسخ", "release")] + delete])
    return InlineKeyboardMarkup([choose, [b("⏳ هنوز پاسخ داده نشده", "info")], delete])


async def refresh_anon_status(bot, message_id: str):
    record = anon_store.get_message(message_id)
    if not record or not record.get("group_message_id"):
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=record["group_chat_id"], message_id=record["group_message_id"],
            reply_markup=anon_keyboard(message_id))
    except Exception as exc:  # مثلاً پیام دستی حذف شده یا تغییری نکرده
        logger.info(f"[anonymous] status update skipped: {exc}")


async def release_reply(bot, admin_id: int):
    """آزادکردن قفل پاسخ این ادمین و به‌روزکردن وضعیت پیام در گروه."""
    message_id = anon_store.get_pending_reply(admin_id)
    anon_store.clear_pending_reply(admin_id)
    if message_id:
        await refresh_anon_status(bot, message_id)


def sender_delete_keyboard(message_id: str):
    return InlineKeyboardMarkup([[_anon_button("🗑 حذف پیام من", "mine", message_id)]])


async def deliver_reply(bot, admin, message_id: str, where: str, *, text=None, source=None) -> bool:
    """ارسال پاسخ برای فرستنده. source=(chat_id, message_id) برای رسانه است."""
    target = anon_store.complete_reply(admin.id, message_id)
    if not target:
        return False
    user_id = int(target["user_id"])
    markup = InlineKeyboardMarkup([[_anon_button("🗑 حذف این پیام", "urdel", message_id)]])
    sent_ids = []
    try:
        if text is not None and len(text) > 4000:
            head = await bot.send_message(chat_id=user_id, text="📩 پاسخ مدیر به پیام ناشناس شما:")
            sent_ids.append(int(head.message_id))
            sent = await bot.send_message(chat_id=user_id, text=text, reply_markup=markup)
            sent_ids.append(int(sent.message_id))
        elif text is not None:
            sent = await bot.send_message(
                chat_id=user_id, text=f"📩 پاسخ مدیر به پیام ناشناس شما:\n\n{text}", reply_markup=markup)
            sent_ids.append(int(sent.message_id))
        else:
            head = await bot.send_message(chat_id=user_id, text="📩 پاسخ مدیر به پیام ناشناس شما:")
            sent_ids.append(int(head.message_id))
            copied = await bot.copy_message(
                chat_id=user_id, from_chat_id=source[0], message_id=source[1], reply_markup=markup)
            sent_ids.append(int(copied.message_id))
    except Exception as exc:
        logger.error(f"Anonymous reply delivery error: {exc}")
        anon_store.restore_pending_reply(admin.id, message_id)
        return False
    anon_store.update_message(message_id, replied_name=str(admin.full_name or admin.id)[:40],
                              replied_by=admin.id, replied_where=where, reply_ids=sent_ids)
    await refresh_anon_status(bot, message_id)
    return True


async def _delete_reply_messages(bot, record: dict) -> bool:
    ok = True
    for reply_id in record.get("reply_ids", []):
        try:
            await bot.delete_message(chat_id=record["user_id"], message_id=reply_id)
        except Exception as exc:
            logger.warning(f"[anonymous] reply delete failed: {exc}")
            ok = False
    return ok


async def delete_anon_from_group(bot, message_id: str, by: str):
    record = anon_store.update_message(message_id, status="deleted")
    if not record:
        return
    chat_id, group_message_id = record["group_chat_id"], record["group_message_id"]
    try:
        await bot.delete_message(chat_id=chat_id, message_id=group_message_id)
    except Exception as exc:  # تلگرام حذف پیام قدیمی را همیشه اجازه نمی‌دهد
        logger.warning(f"[anonymous] group delete failed: {exc}")
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=group_message_id, text=f"🗑 این پیام توسط {by} حذف شد.")
        except Exception:
            await refresh_anon_status(bot, message_id)


async def handle_anon_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """دکمه‌های سمت فرستنده (کاربر عادی)."""
    query = update.callback_query
    action, message_id = query.data.split(":", 1)
    record = anon_store.get_message(message_id)
    if not record or record.get("user_id") != query.from_user.id:
        await query.answer("این پیام دیگر در دسترس نیست.", show_alert=True)
        return
    if action == "anon_urdel":
        ok = await _delete_reply_messages(context.bot, record)
        if ok:
            anon_store.update_message(message_id, reply_deleted=True)
            await refresh_anon_status(context.bot, message_id)
        await query.answer("حذف شد." if ok else "تلگرام اجازهٔ حذف نداد.", show_alert=not ok)
        return
    if record.get("status") == "deleted":
        await query.answer("قبلاً حذف شده است.", show_alert=True)
        return
    await query.answer()
    if action == "anon_mine":
        await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[
            _anon_button("✅ بله، حذف شود", "mineok", message_id),
            _anon_button("انصراف", "mineback", message_id)]]))
    elif action == "anon_mineback":
        await query.edit_message_reply_markup(reply_markup=sender_delete_keyboard(message_id))
    else:
        await delete_anon_from_group(context.bot, message_id, "فرستنده")
        await query.edit_message_text("🗑 پیام ناشناس شما حذف شد.")


async def handle_anon_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    admin = query.from_user
    action, message_id = query.data.split(":", 1)
    record = anon_store.get_message(message_id)
    if not record or record.get("status") == "deleted":
        await query.answer("این پیام حذف شده یا معتبر نیست.", show_alert=True)
        return
    holder = anon_store.reply_holder(message_id)
    if holder and not is_admin(holder):
        anon_store.clear_pending_reply(holder)  # دیگر ادمین نیست؛ قفل آزاد می‌شود
        holder = None
    locked = holder and holder != admin.id

    if action == "anon_info":
        if record.get("status") == "replied":
            note = (f"پاسخ‌دهنده: {record.get('replied_name', '—')}\n"
                    f"محل پاسخ: {ANON_WHERE.get(record.get('replied_where'), '—')}")
        else:
            note = f"در حال پاسخ: {record.get('holder_name', '—')}" if holder else "هنوز پاسخ داده نشده."
        await query.answer(note, show_alert=True)
    elif action in ("anon_here", "anon_reply"):
        if record.get("status") != "sent":
            await query.answer("این پیام معتبر نیست یا قبلاً پاسخ داده شده است.", show_alert=True)
            return
        if locked:
            await query.answer("🔒 ادمین دیگری در حال پاسخ به این پیام است.", show_alert=True)
            return
        previous = anon_store.get_pending_reply(admin.id)
        if not anon_store.set_pending_reply(admin.id, message_id):
            await query.answer("امکان فعال‌سازی پاسخ وجود ندارد.", show_alert=True)
            return
        clear_admin_inputs(context)  # ورودی‌های نیمه‌کارهٔ پنل نباید به‌عنوان پاسخ ارسال شوند
        mode = "group" if action == "anon_here" else "bot"
        anon_store.update_message(message_id, mode=mode, holder_name=str(admin.full_name or admin.id)[:40])
        if previous and previous != message_id:
            await refresh_anon_status(context.bot, previous)
        if mode == "group":
            await query.answer("روی همین پیام Reply کنید و جواب را بنویسید.", show_alert=True)
        else:
            await query.answer("حالت پاسخ فعال شد. به چت ربات بروید.")
            try:
                await context.bot.send_message(
                    chat_id=admin.id,
                    text=f"✍️ پاسخ به پیام ناشناس {message_id[:12]} را همین‌جا ارسال کنید.\n"
                         "برای لغو، دکمه زیر را بزنید یا عبارت «لغو پاسخ» را بفرستید.",
                    reply_markup=ReplyKeyboardMarkup([[KeyboardButton("لغو پاسخ")]], resize_keyboard=True))
            except Exception as exc:
                logger.error(f"Cannot notify admin about anonymous reply: {exc}")
                await release_reply(context.bot, admin.id)
                return
        await refresh_anon_status(context.bot, message_id)
    elif action == "anon_release":
        if locked and not is_owner(admin.id):
            await query.answer("فقط خود آن ادمین یا مالک می‌تواند لغو کند.", show_alert=True)
            return
        await query.answer("پاسخ لغو شد.")
        if holder:
            await release_reply(context.bot, holder)
    elif action == "anon_gdel":
        await query.answer()
        await query.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[
            _anon_button("✅ بله، حذف شود", "gdelok", message_id),
            _anon_button("انصراف", "gdelback", message_id)]]))
    elif action == "anon_gdelback":
        await query.answer()
        await refresh_anon_status(context.bot, message_id)
    elif action == "anon_gdelok":
        await query.answer("حذف شد.")
        await delete_anon_from_group(context.bot, message_id, "ادمین")
    elif action == "anon_adel":
        if record.get("replied_by") != admin.id and not is_owner(admin.id):
            await query.answer("فقط پاسخ‌دهنده یا مالک می‌تواند پاسخ را حذف کند.", show_alert=True)
            return
        ok = await _delete_reply_messages(context.bot, record)
        if ok:
            anon_store.update_message(message_id, reply_deleted=True)
            await refresh_anon_status(context.bot, message_id)
        await query.answer("پاسخ برای فرستنده حذف شد." if ok else "تلگرام اجازهٔ حذف نداد.", show_alert=True)
    else:
        await query.answer("گزینه معتبر نیست.", show_alert=True)


async def handle_group_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """پاسخ «همینجا»: ریپلای ادمینِ قفل‌کننده روی پیام ناشناس در گروه."""
    message = update.effective_message
    admin = update.effective_user
    if not message or not admin or not is_admin(admin.id) or not message.reply_to_message:
        return
    message_id = anon_store.find_by_group_message(
        update.effective_chat.id, message.reply_to_message.message_id)
    if not message_id:
        return
    record = anon_store.get_message(message_id)
    holder = anon_store.reply_holder(message_id)
    # بدون زدن دکمه، ریپلای‌ها گفت‌وگوی عادی ادمین‌ها حساب می‌شوند.
    if record.get("status") != "sent" or holder != admin.id or record.get("mode") != "group":
        return
    ok = await deliver_reply(context.bot, admin, message_id, "group", text=message.text,
                             source=(update.effective_chat.id, message.message_id))
    await message.reply_text("✅ پاسخ برای فرستنده ارسال شد." if ok
                             else "❌ ارسال ناموفق بود؛ ممکن است فرستنده ربات را مسدود کرده باشد.")


async def handle_anonymous_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Copy media without forwarding metadata, preserving the anonymous reply route."""
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if await restart_required(update, context):
        return
    if await collect_broadcast_item(update, context):
        return
    if await try_admin_media_reply(update, context):
        return
    if not context.user_data.get("waiting_for_anonymous_message"):
        return
    if not is_visible("anonymous_message"):
        clear_user_flow(context)
        await update.effective_message.reply_text("ارسال پیام ناشناس در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
        return
    doc = getattr(update.effective_message, "document", None)
    if doc and (doc.file_name or "").lower().endswith(".json"):
        await update.effective_message.reply_text("ارسال فایل json به‌صورت پیام ناشناس ممکن نیست.")
        return
    if not anon_rate_ok(user.id):
        await update.effective_message.reply_text(ANON_RATE_MESSAGE)
        return
    message_id = anon_store.create_message(user.id)
    try:
        messages_group = get_messages_group_id()
        if not messages_group:
            raise RuntimeError("MESSAGES_GROUP_ID is not configured")
        copied = await context.bot.copy_message(
            chat_id=messages_group,
            from_chat_id=update.effective_chat.id,
            message_id=update.effective_message.message_id,
            reply_markup=anon_keyboard(message_id)
        )
        anon_store.update_delivery(message_id, messages_group, copied.message_id)
        clear_user_flow(context)
        await update.effective_message.reply_text(
            "✅ پیام رسانه‌ای شما به‌صورت ناشناس ارسال شد.",
            reply_markup=get_main_menu_keyboard()
        )
        await update.effective_message.reply_text(
            "اگر پشیمان شدی می‌توانی پیامت را حذف کنی:", reply_markup=sender_delete_keyboard(message_id))
    except Exception as exc:
        anon_store.delete_message(message_id)
        anon_rate_refund(user.id)
        logger.error(f"Anonymous media delivery error: {exc}")
        await update.effective_message.reply_text(
            "❌ ارسال پیام رسانه‌ای ناموفق بود. لطفاً دوباره تلاش کنید.",
            reply_markup=get_main_menu_keyboard()
        )


# ------------------ پیام همگانی ------------------
BROADCAST_BUTTON = "📢 پیام همگانی"
BC_SEND = "✅ آماده ارسال"
BC_UNDO = "🗑 حذف آخرین مورد"
BC_CANCEL = "❌ انصراف"
_bc_tasks = set()


def _bc_keyboard():
    return ReplyKeyboardMarkup([[BC_SEND], [BC_UNDO, BC_CANCEL]], resize_keyboard=True)


def _bc_audience_view(selected, exclude=None):
    rows = [[InlineKeyboardButton(("✅ " if key in selected else "▫️ ") + title, callback_data=f"bc_t:{key}")]
            for key, title in broadcast.AUDIENCES.items()]
    count = len(broadcast.recipients(selected, load_db(), exclude=exclude)) if selected else 0
    rows.append([InlineKeyboardButton(f"ادامه ({count} نفر) ⬅️", callback_data="bc_next")])
    rows.append([InlineKeyboardButton("📜 ارسال‌های قبلی / حذف", callback_data="bc_history")])
    return "📢 مخاطبان را انتخاب کنید (چند طرح هم می‌شود):", InlineKeyboardMarkup(rows)


def _bc_delete_button(broadcast_id, title="🗑 حذف برای همه"):
    return InlineKeyboardButton(title, callback_data=f"bc_del:{broadcast_id}")


async def show_broadcast_menu(update, context):
    context.user_data["bc"] = {"selected": [], "items": [], "collecting": False}
    text, markup = _bc_audience_view([], exclude=update.effective_user.id)
    await update.message.reply_text(text, reply_markup=markup)


async def collect_broadcast_item(update, context) -> bool:
    """پیام ادمین را به پیش‌نویس اضافه می‌کند؛ False یعنی در حالت نوشتن نیستیم."""
    draft = context.user_data.get("bc")
    if not draft or not draft["collecting"] or not is_admin(update.effective_user.id):
        return False
    message = update.message
    if len(draft["items"]) >= broadcast.MAX_ITEMS:
        await message.reply_text(f"حداکثر {broadcast.MAX_ITEMS} مورد. «{BC_SEND}» را بزنید.")
        return True
    draft["items"].append(message.message_id)
    group = getattr(message, "media_group_id", None)
    if not group or group != draft.get("last_group"):  # برای آلبوم فقط یک تأیید
        draft["last_group"] = group
        await message.reply_text("➕ اضافه شد. مورد بعدی را بفرستید یا «آماده ارسال» را بزنید.",
                                 reply_markup=_bc_keyboard())
    return True


async def handle_broadcast_text(update, context, text) -> bool:
    draft = context.user_data.get("bc")
    admin_uid = update.effective_user.id
    if not draft or not is_admin(admin_uid):
        return False
    if text in (BC_CANCEL, "بازگشت"):
        context.user_data.pop("bc", None)
        await update.message.reply_text("پیام همگانی لغو شد؛ چیزی ارسال نشد.",
                                        reply_markup=get_admin_keyboard(admin_uid))
        return True
    if is_button_or_command(text):  # دکمهٔ دیگر: پیش‌نویس لغو و دکمه عادی پردازش می‌شود
        context.user_data.pop("bc", None)
        return False
    if not draft["collecting"]:
        return False
    if text == BC_UNDO:
        if draft["items"]:
            draft["items"].pop()
        await update.message.reply_text(f"حذف شد. تعداد موارد: {len(draft['items'])}", reply_markup=_bc_keyboard())
        return True
    if text == BC_SEND:
        if not draft["items"]:
            await update.message.reply_text("هنوز چیزی نفرستاده‌اید.", reply_markup=_bc_keyboard())
            return True
        count = len(broadcast.recipients(draft["selected"], load_db(), exclude=admin_uid))
        await update.message.reply_text(
            f"{len(draft['items'])} مورد برای {count} نفر ارسال شود؟",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🚀 ارسال", callback_data="bc_go"),
                InlineKeyboardButton("انصراف", callback_data="bc_abort")]]))
        return True
    return await collect_broadcast_item(update, context)


async def _run_broadcast(bot, admin_uid, broadcast_id, items, targets):
    try:
        await broadcast.send(bot, broadcast_id, admin_uid, items, targets)
        if broadcast.running.get(broadcast_id):
            done, left = await broadcast.delete(bot, broadcast_id)
            await bot.send_message(chat_id=admin_uid, text=f"⛔ ارسال متوقف شد.\nحذف‌شده: {done} | ناموفق: {left}")
        else:
            record = broadcast.get(broadcast_id)
            await bot.send_message(
                chat_id=admin_uid,
                text=f"✅ ارسال تمام شد.\nموفق: {len(record['sent'])} | ناموفق: {record['failed']}\n"
                     "حذف تا ۴۸ ساعت ممکن است.",
                reply_markup=InlineKeyboardMarkup([[_bc_delete_button(broadcast_id)]]))
    except Exception as exc:  # noqa: BLE001
        logger.error(f"[broadcast] {broadcast_id} failed: {exc}")
        broadcast.update(broadcast_id, status="failed")
        try:
            await bot.send_message(chat_id=admin_uid, text=f"❌ ارسال یا حذف پیام همگانی با خطا متوقف شد: {exc}")
        except Exception:  # noqa: BLE001
            pass
    finally:
        broadcast.running.pop(broadcast_id, None)


def _bc_background(coroutine):
    task = asyncio.create_task(coroutine)
    _bc_tasks.add(task)
    task.add_done_callback(_bc_tasks.discard)


async def handle_broadcast_callback(update, context):
    query = update.callback_query
    admin_uid = query.from_user.id
    data = query.data
    draft = context.user_data.get("bc")

    if data == "bc_history":
        await query.answer()
        rows = [[_bc_delete_button(
            bid, f"🗑 {backup_manager.format_time(r['created'])[5:16]} | {r['label'][:20]} | {len(r['sent'])}")]
            for bid, r in broadcast.history() if r["status"] != "deleted" and r["sent"]][:10]
        await _safe_edit(query, "برای حذف از چت گیرنده‌ها روی ارسال بزنید:" if rows else "ارسالی برای حذف نیست.",
                         InlineKeyboardMarkup(rows) if rows else None)
        return

    if data.startswith("bc_del:"):
        broadcast_id = data.split(":", 1)[1]
        if broadcast_id in broadcast.running:
            broadcast.running[broadcast_id] = True
            await query.answer("در حال توقف و حذف...")
            return
        record = broadcast.get(broadcast_id)
        if not record:
            await query.answer("این ارسال پیدا نشد.", show_alert=True)
            return
        if time.time() - record["created"] > 48 * 3600:
            await query.answer("بیش از ۴۸ ساعت گذشته؛ تلگرام دیگر اجازهٔ حذف نمی‌دهد.", show_alert=True)
            return
        await query.answer("حذف شروع شد.")

        async def remove():
            broadcast.running[broadcast_id] = False
            try:
                done, left = await broadcast.delete(context.bot, broadcast_id)
                await context.bot.send_message(
                    chat_id=admin_uid,
                    text=f"🗑 حذف انجام شد.\nموفق: {done} | ناموفق: {left}")
            finally:
                broadcast.running.pop(broadcast_id, None)

        broadcast.running[broadcast_id] = False  # جلوی دوبار زدن
        _bc_background(remove())
        return

    if not draft:
        await query.answer("منقضی شده؛ دوباره «پیام همگانی» را بزنید.", show_alert=True)
        return
    if data.startswith("bc_t:") and not draft["collecting"]:
        key = data.split(":", 1)[1]
        if key not in broadcast.AUDIENCES:
            await query.answer()
            return
        selected = set(draft["selected"]) ^ {key}
        if key == "all" and key in selected:
            selected = {"all"}
        elif key != "all":
            selected.discard("all")
        draft["selected"] = sorted(selected)
        await query.answer()
        await _safe_edit(query, *_bc_audience_view(draft["selected"], exclude=admin_uid))
    elif data == "bc_next" and not draft["collecting"]:
        if not broadcast.recipients(draft["selected"], load_db(), exclude=admin_uid):
            await query.answer("مخاطبی انتخاب نشده یا کسی در این طرح نیست.", show_alert=True)
            return
        draft["collecting"] = True
        await query.answer()
        await context.bot.send_message(
            chat_id=admin_uid,
            text="حالا متن، ویس، عکس، ویدیو، فایل و... را بفرستید (می‌توانید چند تا باشد).\n"
                 "پیش از ارسال، اصل پیام‌ها را از این چت پاک نکنید.",
            reply_markup=_bc_keyboard())
    elif data == "bc_abort":
        context.user_data.pop("bc", None)
        await query.answer("لغو شد.")
        await context.bot.send_message(chat_id=admin_uid, text="چیزی ارسال نشد.",
                                       reply_markup=get_admin_keyboard(admin_uid))
    elif data == "bc_go" and draft["items"]:
        targets = broadcast.recipients(draft["selected"], load_db(), exclude=admin_uid)
        context.user_data.pop("bc", None)  # پیش از هر await، تا دوبار ارسال نشود
        label = "، ".join(broadcast.AUDIENCES[key] for key in draft["selected"])
        broadcast_id = broadcast.create(label, len(targets))
        broadcast.running[broadcast_id] = False
        await query.answer()
        await _safe_edit(query, f"⏳ در حال ارسال به {len(targets)} نفر...",
                         InlineKeyboardMarkup([[_bc_delete_button(broadcast_id, "⛔ توقف و حذف")]]))
        await context.bot.send_message(chat_id=admin_uid, text="ارسال در پس‌زمینه انجام می‌شود.",
                                       reply_markup=get_admin_keyboard(admin_uid))
        _bc_background(_run_broadcast(context.bot, admin_uid, broadcast_id, draft["items"], targets))
    else:
        await query.answer()


async def track_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """هر کاربری که در پیوی با ربات کار کند در فهرست «همه» ثبت می‌شود."""
    chat, user = update.effective_chat, update.effective_user
    if chat and user and chat.type == "private":
        broadcast.add_user(user.id)


async def handle_broadcast_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await collect_broadcast_item(update, context)


# ------------------ پنل ادمین (اینلاین) ------------------


async def show_admin_panel(update: Update, key, title):
    kb = [
        [InlineKeyboardButton("مشاهده اسامی افراد",
                              callback_data=f"list_{key}_0")],
        [InlineKeyboardButton("حذف دانش‌آموز خاص",
                              callback_data=f"delselect_{key}_0")],
        [InlineKeyboardButton("حذف لیست ⚠️", callback_data=f"clearall_{key}")]
    ]
    await update.message.reply_text(f"مدیریت {title}:", reply_markup=InlineKeyboardMarkup(kb))


def parse_page_callback(data: str):
    """
    مثال:
    list_monthly_plan_0
    خروجی:
    mode = list
    key = monthly_plan
    page = 0
    """
    parts = data.split("_")

    if len(parts) < 3:
        raise ValueError(f"callback_data نامعتبر است: {data}")

    mode = parts[0]
    page = int(parts[-1])
    key = "_".join(parts[1:-1])

    return mode, key, page


def record_tag(record: dict) -> str:
    """برچسب کوتاه و پایدار یک ثبت‌نام برای دکمه‌ها؛ تا دکمهٔ قدیمی پس از حذف یک ردیف روی نفر دیگری اثر نکند."""
    rid = record.get("registration_id") if isinstance(record, dict) else None
    if rid:
        return str(rid)[:8]
    stable = {k: v for k, v in record.items() if k != "followup_status"} if isinstance(record, dict) else record
    raw = json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:8]


def record_ref(index: int, record: dict) -> str:
    return f"{index}x{record_tag(record)}"


def resolve_record(records: list, index: int, tag):
    """اندیس فعلی رکوردی که دکمه به آن اشاره دارد، یا None. دکمه‌های قدیمیِ بدون برچسب پذیرفته نمی‌شوند."""
    if not tag:
        return None
    if 0 <= index < len(records) and record_tag(records[index]) == tag:
        return index
    for i, record in enumerate(records):  # ردیف جابه‌جا شده است (مثلاً ردیفی بالاتر حذف شده)
        if record_tag(record) == tag:
            return i
    return None


def parse_ref(token: str):
    index, _, tag = token.partition("x")
    return int(index), (tag or None)


def parse_index_callback(data: str):
    """
    مثال:
    info_monthly_plan_4xab12cd34
    خروجی: (info, monthly_plan, 4, ab12cd34)
    """
    parts = data.split("_")

    if len(parts) < 3:
        raise ValueError(f"callback_data نامعتبر است: {data}")

    action = parts[0]
    index, tag = parse_ref(parts[-1])
    key = "_".join(parts[1:-1])

    return action, key, index, tag


def parse_key_callback(data: str):
    """
    مثال:
    clearall_monthly_plan
    خروجی:
    action = clearall
    key = monthly_plan
    """
    action, key = data.split("_", 1)
    return action, key


def build_messages_list():
    """فهرست پیام‌های قابل‌ویرایش؛ ✏️ یعنی ویرایش شده و (+n) تعداد پیام‌های اضافه."""
    custom = msgs.custom_keys()
    counts = msgs.extra_counts()
    rows = [
        [InlineKeyboardButton(
            ("✏️ " if key in custom else "") + meta["title"] + (f" (+{counts[key]})" if key in counts else ""),
            callback_data=f"msg_open:{key}")]
        for key, meta in msgs.MESSAGES.items()
    ]
    text = ("📝 تنظیم پیام دکمه‌ها\n\nدکمه‌ای را که می‌خواهید پیامش را تغییر دهید یا برایش پیام اضافه کنید انتخاب کنید. "
            "تغییرات بلافاصله اعمال می‌شود و نیازی به آپدیت کد نیست.\n✏️ = ویرایش‌شده | (+۲) = دو پیام اضافه")
    return text, InlineKeyboardMarkup(rows)


EXTRAS_PER_PAGE = 8


def _preview(text: str, limit: int = 30) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[:limit] + "…"


def build_message_view(key: str, page: int = 0):
    meta = msgs.MESSAGES[key]
    custom = msgs.is_custom(key)
    items = msgs.extras(key)
    pages = max(1, -(-len(items) // EXTRAS_PER_PAGE))
    page = min(max(page, 0), pages - 1)
    lines = [f"📝 {meta['title']}", "وضعیت: " + ("ویرایش‌شده ✏️" if custom else "پیش‌فرض"),
             f"پیام‌های اضافه: {len(items)}", "",
             "متن اصلی:", "――――――", msgs.get(key), "――――――"]
    hints = [msgs.PLACEHOLDER_HELP[name] for name in meta["placeholders"]]
    if hints:
        lines += ["", "متغیرهای قابل استفاده (همان‌طور که هستند بنویسید):"] + hints
    rows = [[InlineKeyboardButton("✏️ ویرایش متن اصلی", callback_data=f"msg_edit:{key}")],
            [InlineKeyboardButton("➕ افزودن پیام", callback_data=f"msg_xadd:{key}")]]
    start = page * EXTRAS_PER_PAGE
    for number, item in enumerate(items[start:start + EXTRAS_PER_PAGE], start=start + 2):
        rows.append([InlineKeyboardButton(f"پیام {number}: {_preview(item['text'])}",
                                          callback_data=f"msg_xopen:{key}:{item['id']}")])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️ قبلی", callback_data=f"msg_page:{key}:{page - 1}"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton("بعدی ▶️", callback_data=f"msg_page:{key}:{page + 1}"))
        rows.append(nav)
    if custom:
        rows.append([InlineKeyboardButton("↩️ متن اصلی به پیش‌فرض", callback_data=f"msg_reset:{key}")])
    rows.append([InlineKeyboardButton("🔙 فهرست پیام‌ها", callback_data="msg_list")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def build_extra_view(key: str, item_id: str):
    """صفحهٔ یک پیام اضافه؛ اگر حذف شده باشد None."""
    items = msgs.extras(key)
    index = next((n for n, item in enumerate(items) if item["id"] == item_id), None)
    if index is None:
        return None
    text = "\n".join([f"📝 {msgs.MESSAGES[key]['title']}", f"پیام {index + 2} از {len(items) + 1}", "",
                      "――――――", items[index]["text"], "――――――"])
    ref = f"{key}:{item_id}"
    rows = [[InlineKeyboardButton("✏️ ویرایش", callback_data=f"msg_xedit:{ref}"),
             InlineKeyboardButton("🗑 حذف", callback_data=f"msg_xdel:{ref}")]]
    move = []
    if index > 0:
        move.append(InlineKeyboardButton("⬆️ بالاتر", callback_data=f"msg_xup:{ref}"))
    if index < len(items) - 1:
        move.append(InlineKeyboardButton("⬇️ پایین‌تر", callback_data=f"msg_xdown:{ref}"))
    if move:
        rows.append(move)
    rows.append([InlineKeyboardButton("🔙 بازگشت به فهرست",
                                      callback_data=f"msg_page:{key}:{index // EXTRAS_PER_PAGE}")])
    return text, InlineKeyboardMarkup(rows)


MESSAGES_DONE_BUTTON = "✅ پایان"


async def _ask_message_text(query, context, key: str, target: str, title: str):
    """منتظر متن می‌ماند. target: «کلید» (متن اصلی)، «کلید:+» (افزودن) یا «کلید:شناسه»."""
    await begin_admin_input(context, query.from_user.id, "awaiting_message_input", target)
    await query.answer()
    hints = "\n".join(msgs.PLACEHOLDER_HELP[name] for name in msgs.MESSAGES[key]["placeholders"])
    adding = target.endswith(":+")
    await context.bot.send_message(
        chat_id=query.from_user.id,
        text=(f"✏️ {title} (حداکثر {msgs.MAX_LENGTH} نویسه برای هر پیام، متن ساده)."
              + (f"\n\nمتغیرها:\n{hints}" if hints else "")
              + (f"\n\nهر تعداد پیام که می‌خواهید یکی‌یکی بفرستید و آخر کار «{MESSAGES_DONE_BUTTON}» را بزنید."
                 if adding else "\n\nبرای انصراف «بازگشت» را بزنید.")),
        reply_markup=ReplyKeyboardMarkup(
            [[MESSAGES_DONE_BUTTON]] if adding else [["بازگشت"]], resize_keyboard=True),
    )


async def handle_message_text_input(update, context, text: str) -> bool:
    """متنی که ادمین برای یک پیام فرستاده. False یعنی متن باید عادی پردازش شود."""
    u_id = update.effective_user.id
    key, _, item_id = context.user_data["awaiting_message_input"].partition(":")
    adding = item_id == "+"
    if text == MESSAGES_DONE_BUTTON and adding or is_button_or_command(text):
        context.user_data.pop("awaiting_message_input", None)
        if adding and text in (MESSAGES_DONE_BUTTON, "بازگشت"):
            await update.message.reply_text("افزودن پیام تمام شد.", reply_markup=get_admin_keyboard(u_id))
            view_text, markup = build_message_view(key)
            await update.message.reply_text(view_text, reply_markup=markup)
            return True
        if text == "بازگشت":
            await update.message.reply_text("تغییر لغو شد.", reply_markup=get_admin_keyboard(u_id))
            return True
        return False  # دکمهٔ دیگری زده شد؛ ورودی لغو و دکمه عادی پردازش می‌شود.
    try:
        if adding:
            msgs.add_extra(key, text)
        elif item_id:
            if not msgs.set_extra(key, item_id, text):
                context.user_data.pop("awaiting_message_input", None)
                await update.message.reply_text("این پیام دیگر وجود ندارد.", reply_markup=get_admin_keyboard(u_id))
                return True
        else:
            msgs.set_message(key, text)
    except ValueError:
        await update.message.reply_text(
            f"متن خالی یا بیش از {msgs.MAX_LENGTH} نویسه است. دوباره بفرستید یا «بازگشت» را بزنید.")
        return True
    except Exception as exc:
        logger.error(f"[messages] save failed: {exc}")
        await update.message.reply_text("ذخیره انجام نشد.")
        return True
    if adding:  # حالت افزودن باز می‌ماند تا پیام بعدی
        await update.message.reply_text(
            f"✅ اضافه شد (تعداد پیام‌های اضافه: {len(msgs.extras(key))}). "
            f"پیام بعدی را بفرستید یا «{MESSAGES_DONE_BUTTON}» را بزنید.")
        return True
    context.user_data.pop("awaiting_message_input", None)
    await update.message.reply_text("✅ پیام ذخیره شد و از همین الان اعمال می‌شود.",
                                    reply_markup=get_admin_keyboard(u_id))
    view = (build_extra_view(key, item_id) if item_id else None) or build_message_view(key)
    await update.message.reply_text(view[0], reply_markup=view[1])
    return True


async def handle_extra_message_callback(query, context, action: str, key: str, item_id: str):
    view = build_extra_view(key, item_id)
    if view is None:
        await query.answer("این پیام دیگر وجود ندارد.", show_alert=True)
        await _safe_edit(query, *build_message_view(key))
        return
    if action == "msg_xedit":
        await _ask_message_text(query, context, key, f"{key}:{item_id}", "متن جدید این پیام را بفرستید")
        return
    if action == "msg_xdel":
        await query.answer()
        await _safe_edit(query, view[0] + "\n\n⚠️ این پیام حذف شود؟", InlineKeyboardMarkup([[
            InlineKeyboardButton("بله، حذف شود", callback_data=f"msg_xdelok:{key}:{item_id}"),
            InlineKeyboardButton("انصراف", callback_data=f"msg_xopen:{key}:{item_id}")]]))
        return
    try:
        if action == "msg_xdelok":
            msgs.delete_extra(key, item_id)
            await query.answer("حذف شد.")
            view = build_message_view(key)
        else:
            if action in ("msg_xup", "msg_xdown"):
                msgs.move_extra(key, item_id, -1 if action == "msg_xup" else 1)
                view = build_extra_view(key, item_id) or build_message_view(key)
            await query.answer()
    except Exception as exc:
        logger.error(f"[messages] change failed: {exc}")
        await query.answer("ذخیره انجام نشد.", show_alert=True)
        return
    await _safe_edit(query, *view)


async def _safe_edit(query, text, markup):
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except Exception as exc:  # مثلاً «Message is not modified»
        logger.info(f"[messages] edit skipped: {exc}")


async def handle_message_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    if data == "msg_list":
        await query.answer()
        text, markup = build_messages_list()
        await _safe_edit(query, text, markup)
        return
    action, _, rest = data.partition(":")
    key, _, arg = rest.partition(":")
    if key not in msgs.MESSAGES:
        await query.answer("پیام معتبر نیست.", show_alert=True)
        return
    if action == "msg_open":
        await query.answer()
        text, markup = build_message_view(key)
        await _safe_edit(query, text, markup)
    elif action == "msg_edit":
        await _ask_message_text(query, context, key, key, f"متن جدید «{msgs.MESSAGES[key]['title']}» را بفرستید")
    elif action == "msg_xadd":
        await _ask_message_text(query, context, key, f"{key}:+", f"پیام جدید برای «{msgs.MESSAGES[key]['title']}» را بفرستید")
    elif action == "msg_page" and arg.isdecimal():
        await query.answer()
        await _safe_edit(query, *build_message_view(key, int(arg)))
    elif action in ("msg_xopen", "msg_xedit", "msg_xdel", "msg_xdelok", "msg_xup", "msg_xdown"):
        await handle_extra_message_callback(query, context, action, key, arg)
    elif action == "msg_reset":
        try:
            existed = msgs.reset_message(key)
        except Exception as exc:
            logger.error(f"[messages] reset failed: {exc}")
            await query.answer("بازگردانی انجام نشد.", show_alert=True)
            return
        await query.answer("به پیش‌فرض برگشت." if existed else "این پیام از قبل پیش‌فرض است.")
        text, markup = build_message_view(key)
        await _safe_edit(query, text, markup)
    else:
        await query.answer()


async def my_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"شناسه عددی شما: {update.effective_user.id}\n\nاین عدد را برای مالک ربات بفرستید تا شما را ادمین کند.")


def build_admins_view(viewer_id):
    """صفحهٔ مدیریت ادمین‌ها؛ دکمهٔ دادن/گرفتن دسترسی فقط برای مالک است."""
    owner = is_owner(viewer_id)
    extra = admin_store.list_extra_admins()
    lines = ["👥 مدیریت ادمین‌ها", "", f"👑 مالک: {ADMIN_ID}"]
    rows = []
    if extra:
        lines.append("")
        lines.append("ادمین‌ها:")
        for uid, source in sorted(extra.items()):
            manager = admin_store.is_manager(uid)
            note = " (ثابت — از تنظیمات سرور)" if source == "env" else ""
            lines.append(f"• {uid}{note}" + (" 🔑 مدیر ادمین‌ها" if manager else ""))
            row = []
            if owner:
                row.append(InlineKeyboardButton(
                    f"{'🟢' if manager else '🔴'} دسترسی مدیریت {uid}",
                    callback_data=f"adm_perm:{uid}:{0 if manager else 1}"))
            # ادمین مجاز نمی‌تواند ادمین مجاز دیگری (یا خودش) را حذف کند.
            if source != "env" and (owner or not manager):
                row.append(InlineKeyboardButton(f"🗑 حذف {uid}", callback_data=f"adm_del:{uid}"))
            if row:
                rows.append(row)
    else:
        lines.append("\nهنوز ادمین دیگری اضافه نشده است.")
    rows.append([InlineKeyboardButton("➕ افزودن ادمین", callback_data="adm_add")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def add_admin_from_message(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """شناسهٔ عددی (یا پیام فوروارد‌شده از کاربر) را به‌عنوان ادمین جدید ثبت می‌کند."""
    origin = getattr(update.message, "forward_origin", None)
    sender = getattr(origin, "sender_user", None)
    if origin is not None and sender is None:
        # فرستندهٔ اصلی پنهان است (یا پیام از کانال است)؛ متن پیام نباید به‌عنوان شناسه خوانده شود.
        await update.message.reply_text(
            "فرستندهٔ این پیام فورواردی پنهان است. شناسهٔ عددی کاربر را بفرستید "
            "(کاربر می‌تواند /myid را برای ربات بفرستد) یا «بازگشت» را بزنید.")
        return
    candidate = sender.id if sender is not None else text
    try:
        status = admin_store.add_admin(candidate, owner_id=ADMIN_ID)
    except ValueError:
        await update.message.reply_text(
            "شناسه نامعتبر است. یک شناسهٔ عددی بفرستید (کاربر می‌تواند /myid را برای ربات بفرستد)"
            " یا یک پیام از او فوروارد کنید. برای انصراف «بازگشت» را بزنید.")
        return
    except Exception as exc:
        logger.error(f"Admin add error: {exc}")
        context.user_data.pop("awaiting_admin_input", None)
        await update.message.reply_text("ذخیره انجام نشد.", reply_markup=get_admin_keyboard(update.effective_user.id))
        return
    context.user_data.pop("awaiting_admin_input", None)
    messages = {
        "owner": "این شناسهٔ خود مالک ربات است و از قبل ادمین است.",
        "exists": "این کاربر از قبل ادمین است.",
        "added": "✅ ادمین جدید اضافه شد.",
    }
    await update.message.reply_text(messages[status], reply_markup=get_admin_keyboard(update.effective_user.id))
    if status == "added":
        uid = admin_store.parse_user_id(candidate)
        try:
            await context.bot.send_message(
                chat_id=uid, text="شما به‌عنوان ادمین ربات اضافه شدید. برای دیدن پنل مدیریت /start را بزنید.")
        except Exception as exc:
            logger.warning(f"Could not notify new admin: {exc}")
            await update.message.reply_text(
                "⚠️ پیام اطلاع‌رسانی به او نرسید؛ احتمالاً هنوز ربات را Start نکرده است. از او بخواهید /start بزند.")
    view_text, markup = build_admins_view(update.effective_user.id)
    await update.message.reply_text(view_text, reply_markup=markup)


async def handle_admin_mgmt_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("شما اجازه دسترسی به این بخش را ندارید.", show_alert=True)
        return
    if not can_manage_admins(query.from_user.id):
        await query.answer(NO_ADMIN_MGMT_ACCESS, show_alert=True)
        return
    data = query.data
    if data.startswith("adm_perm:"):
        if not is_owner(query.from_user.id):
            await query.answer("فقط مالک ربات می‌تواند دسترسی بدهد یا بگیرد.", show_alert=True)
            return
        try:
            _, target, value = data.split(":")
            target = admin_store.parse_user_id(target)
            found = admin_store.set_manager(target, value == "1")
        except ValueError:
            await query.answer("شناسه معتبر نیست.", show_alert=True)
            return
        except Exception as exc:
            logger.error(f"Admin permission error: {exc}")
            await query.answer("ذخیره انجام نشد.", show_alert=True)
            return
        if not found:
            await query.answer("این ادمین دیگر وجود ندارد.", show_alert=True)
        else:
            await query.answer("دسترسی داده شد." if value == "1" else "دسترسی گرفته شد.")
            try:  # کیبورد او هم به‌روز می‌شود
                await context.bot.send_message(
                    chat_id=target,
                    text="🔑 دسترسی مدیریت ادمین‌ها به شما داده شد." if value == "1"
                    else "دسترسی مدیریت ادمین‌ها از شما برداشته شد.",
                    reply_markup=get_admin_keyboard(target))
            except Exception as exc:
                logger.warning(f"Could not notify admin about permission: {exc}")
        view_text, markup = build_admins_view(query.from_user.id)
        await _safe_edit(query, view_text, markup)
        return
    if data == "adm_add":
        await begin_admin_input(context, query.from_user.id, "awaiting_admin_input")
        await query.answer()
        await context.bot.send_message(
            chat_id=query.from_user.id,
            text="شناسهٔ عددی کاربر را بفرستید، یا یکی از پیام‌های او را فوروارد کنید.\n"
                 "کاربر می‌تواند با ارسال /myid به ربات شناسهٔ خودش را بگیرد.\nبرای انصراف «بازگشت» را بزنید.",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
        )
        return
    if data.startswith("adm_del:"):
        try:
            target = admin_store.parse_user_id(data.split(":", 1)[1])
            if admin_store.is_manager(target) and not is_owner(query.from_user.id):
                await query.answer("حذف ادمین مجاز فقط با مالک ربات است.", show_alert=True)
                return
            status = admin_store.remove_admin(target)
        except ValueError:
            await query.answer("شناسه معتبر نیست.", show_alert=True)
            return
        except Exception as exc:
            logger.error(f"Admin remove error: {exc}")
            await query.answer("حذف انجام نشد.", show_alert=True)
            return
        if status == "env":
            await query.answer("این ادمین از تنظیمات سرور آمده و از ربات قابل حذف نیست.", show_alert=True)
            return
        await query.answer("ادمین حذف شد." if status == "removed" else "این ادمین دیگر وجود ندارد.")
        view_text, markup = build_admins_view(query.from_user.id)
        await _safe_edit(query, view_text, markup)
        return
    await query.answer()


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if str(query.data).startswith(("anon_mine", "anon_urdel:")):
        await handle_anon_user_callback(update, context)
        return

    if not is_admin(query.from_user.id):
        await query.answer("شما اجازه دسترسی به این بخش را ندارید.", show_alert=True)
        return

    admin_uid = query.from_user.id
    data = query.data
    if data.startswith("bc_"):
        await handle_broadcast_callback(update, context)
        return
    if data.startswith("adm_"):
        await handle_admin_mgmt_callback(update, context)
        return
    if data.startswith("msg_"):
        await handle_message_settings_callback(update, context)
        return
    if data.startswith("bk_"):
        await handle_backup_callback(update, context)
        return
    if data.startswith("anon_") and ":" in data:
        await handle_anon_admin_callback(update, context)
        return

    if data == "anon_reply_cancel":
        await release_reply(context.bot, admin_uid)
        await query.answer("پاسخ لغو شد.")
        try:
            await context.bot.send_message(
                chat_id=admin_uid, text="عملیات پاسخ لغو شد.", reply_markup=get_admin_keyboard(admin_uid)
            )
        except Exception as exc:
            logger.error(f"Cannot restore admin keyboard after cancel: {exc}")
        return

    if data == "menu_cat:membership":
        await query.answer()
        await query.edit_message_text(
            membership_status_text(), reply_markup=build_menu_management_keyboard("membership"))
        return

    if data == "menu_cat:support":
        await query.answer()
        await query.edit_message_text(
            support_status_text(), reply_markup=build_menu_management_keyboard("support"))
        return

    if data.startswith(("member_toggle:", "member_set:", "member_clear:")):
        action, key = data.split(":", 1)
        if action == "member_toggle":
            if key not in MEMBERSHIP_KINDS:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            try:
                flag = f"membership_{key}_lock"
                set_feature_flag(flag, not feature_enabled(flag))
            except Exception as exc:
                logger.error(f"Membership lock update error: {exc}")
                await query.answer("ذخیره تنظیمات انجام نشد.", show_alert=True)
                return
            await query.answer("تنظیمات ذخیره شد.")
        elif action == "member_clear":
            if key not in MEMBERSHIP_FIELDS:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            try:
                set_membership_value(key, None)
            except Exception as exc:
                logger.error(f"Membership setting clear error: {exc}")
                await query.answer("ذخیره تنظیمات انجام نشد.", show_alert=True)
                return
            await query.answer("به مقدار env برگشت.")
        else:
            if key not in MEMBERSHIP_FIELDS:
                await query.answer("شناسه معتبر نیست.", show_alert=True)
                return
            await begin_admin_input(context, admin_uid, "awaiting_membership_input", key)
            await query.answer()
            example = "-1001234567890" if key.endswith("_id") else "https://t.me/your_channel"
            await context.bot.send_message(
                chat_id=admin_uid,
                text=f"✏️ مقدار جدید «{MEMBERSHIP_FIELD_TITLES[key]}» را بفرستید.\nمثال: {example}\nبرای انصراف «بازگشت» را بزنید.",
                reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
            )
            return
        if key == "support_url":
            await query.edit_message_text(
                support_status_text(), reply_markup=build_menu_management_keyboard("support"))
            return
        await query.edit_message_text(
            membership_status_text(), reply_markup=build_menu_management_keyboard("membership"))
        return

    if data.startswith("menu_cat:"):
        category = data.split(":", 1)[1]
        if category not in (*MENU_CATEGORIES.keys(), "features"):
            await query.answer("دسته‌بندی معتبر نیست.", show_alert=True)
            return
        await query.answer()
        title = "کنترل قابلیت‌ها" if category == "features" else MENU_CATEGORIES[category]
        await query.edit_message_text(
            f"⚙️ {title}\n\nبرای تغییر وضعیت، روی دکمه مربوطه بزنید. «پیش‌فرض» وضعیت اولیه همان دکمه را برمی‌گرداند.",
            reply_markup=build_menu_management_keyboard(category)
        )
        return

    if data in ("menu_home", "menu_admin_home"):
        await query.answer()
        await query.edit_message_text(
            "⚙️ مدیریت منو و امکانات FormulaOne\n\nیک بخش را انتخاب کنید:",
            reply_markup=build_menu_management_keyboard()
        )
        return

    if data.startswith(("menu_toggle:", "menu_reset:")):
        action, item_id = data.split(":", 1)
        if item_id not in MENU_ITEMS:
            await query.answer("شناسه منو معتبر نیست.", show_alert=True)
            return
        try:
            if action == "menu_reset":
                reset_visibility(item_id)
            else:
                current = load_settings()["menu_visibility"].get(item_id, MENU_ITEMS[item_id]["default"])
                set_visibility(item_id, not current)
        except Exception as exc:
            logger.error(f"Menu settings update error: {exc}")
            await query.answer("ذخیره تنظیمات انجام نشد.", show_alert=True)
            return
        category = MENU_ITEMS[item_id].get("category")
        await query.answer("تنظیمات ذخیره شد.")
        title = MENU_CATEGORIES.get(category, "مدیریت منو")
        await query.edit_message_text(
            f"⚙️ {title}\n\nتنظیمات ذخیره شد. کیبورد کاربران در شروع یا تعامل بعدی از تنظیمات جدید ساخته می‌شود.",
            reply_markup=build_menu_management_keyboard(category)
        )
        return

    if data.startswith("feature_toggle:"):
        flag = data.split(":", 1)[1]
        if flag not in ("free_analysis_enabled",):
            await query.answer("شناسه قابلیت معتبر نیست.", show_alert=True)
            return
        try:
            set_feature_flag(flag, not feature_enabled(flag))
        except Exception as exc:
            logger.error(f"Feature flag update error: {exc}")
            await query.answer("ذخیره تنظیمات انجام نشد.", show_alert=True)
            return
        await query.answer("تنظیمات ذخیره شد.")
        await query.edit_message_text(
            "⚙️ کنترل قابلیت‌ها\n\nوضعیت قابلیت‌ها ذخیره شد.",
            reply_markup=build_menu_management_keyboard("features")
        )
        return

    # بقیهٔ دکمه‌ها خودشان answer نمی‌کنند؛ بدون آن دکمه تا چند ثانیه در حال بارگذاری می‌ماند.
    await query.answer()
    db = load_db()

    # --------------------------------------------------
    # نمایش لیست افراد یا منوی حذف افراد
    # --------------------------------------------------
    if data.startswith("list_") or data.startswith("delselect_"):
        try:
            mode, key, page = parse_page_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("خطا در اطلاعات دکمه.")
            return

        users = db.get(key, [])

        if not users:
            await query.edit_message_text("لیست خالی است.")
            return

        page_size = 20
        page = min(max(page, 0), (len(users) - 1) // page_size)  # پس از حذف‌ها صفحهٔ قدیمی دیگر وجود ندارد
        start_idx = page * page_size
        end_idx = start_idx + page_size
        batch = users[start_idx:end_idx]

        buttons = []

        for i, user in enumerate(batch):
            real_index = start_idx + i
            name = str(user.get("name") or "").strip()[:60] or "بدون نام"  # دکمهٔ بی‌متن کل پیام را رد می‌کند

            ref = record_ref(real_index, user)
            if mode == "list":
                callback_data = f"info_{key}_{ref}"
            else:
                callback_data = f"askdel_{key}_{ref}"

            buttons.append([
                InlineKeyboardButton(
                    name,
                    callback_data=callback_data
                )
            ])

        navigation = []

        if page > 0:
            navigation.append(
                InlineKeyboardButton(
                    "⬅️ صفحه قبل",
                    callback_data=f"{mode}_{key}_{page - 1}"
                )
            )

        if end_idx < len(users):
            navigation.append(
                InlineKeyboardButton(
                    "صفحه بعد ➡️",
                    callback_data=f"{mode}_{key}_{page + 1}"
                )
            )

        if navigation:
            buttons.append(navigation)

        title = "اسامی دانش‌آموزان" if mode == "list" else "دانش‌آموز موردنظر برای حذف را انتخاب کنید"

        await query.edit_message_text(
            title,
            reply_markup=InlineKeyboardMarkup(buttons)
        )
        return

    # --------------------------------------------------
    # تغییر وضعیت پیگیری ثبت‌نام (فقط ادمین)
    # --------------------------------------------------
    if data.startswith("regstatus_"):
        parts = data.split("_")
        if len(parts) < 4:
            await query.edit_message_text("اطلاعات وضعیت نامعتبر است.")
            return
        status_token = parts[-1]
        status = {"progress": "in_progress"}.get(status_token, status_token)
        try:
            index, tag = parse_ref(parts[-2])
        except ValueError:
            await query.edit_message_text("شناسه ثبت‌نام نامعتبر است.")
            return
        key = "_".join(parts[1:-2])
        allowed_statuses = {"new", "in_progress", "completed", "cancelled"}
        if status not in allowed_statuses or key not in db:
            await query.edit_message_text("وضعیت یا دسته‌بندی نامعتبر است.")
            return
        records = db.get(key, [])
        index = resolve_record(records, index, tag)
        if index is None:
            await query.edit_message_text("این ثبت‌نام دیگر وجود ندارد یا دکمه قدیمی است؛ لیست را دوباره باز کنید.")
            return
        records[index]["followup_status"] = status
        await save_db_and_backup(db)
        labels = {"new": "جدید", "in_progress": "در حال پیگیری", "completed": "تکمیل‌شده", "cancelled": "لغوشده"}
        await query.edit_message_text(f"وضعیت پیگیری ثبت‌نام به «{labels[status]}» تغییر کرد.\nبرای مشاهده جزئیات دوباره روی نام ثبت‌نام بزنید.")
        return

    # --------------------------------------------------
    # نمایش مشخصات یک فرد
    # --------------------------------------------------
    if data.startswith("info_"):
        try:
            action, key, index, tag = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات دکمه نامعتبر است.")
            return

        users = db.get(key, [])
        index = resolve_record(users, index, tag)

        if index is None:
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد یا دکمه قدیمی است؛ لیست را دوباره باز کنید.")
            return

        user = users[index]

        details = str(user.get("details", "بدون اطلاعات"))
        if len(details) > 3200:  # پیام نهایی باید زیر سقف ۴۰۹۶ نویسهٔ تلگرام بماند
            details = details[:3200] + "\n… (ادامهٔ متن کوتاه شد)"
        name = user.get("name", "بدون نام")
        username = user.get("username", "بدون یوزرنیم")
        telegram_id = user.get("id", "نامشخص")
        plan = user.get("plan", "نامشخص")

        message = (
            f"👤 نام و نام خانوادگی:\n{name}\n\n"
            f"🔗 یوزرنیم تلگرام:\n{username}\n\n"
            f"🆔 آیدی عددی:\n{telegram_id}\n\n"
            f"📋 طرح انتخابی:\n{plan}\n\n"
            f"📝 اطلاعات کامل ارسالی:\n{details}"
        )

        status = user.get("followup_status", "new")
        status_labels = {"new": "جدید", "in_progress": "در حال پیگیری", "completed": "تکمیل‌شده", "cancelled": "لغوشده"}
        ref = record_ref(index, user)
        status_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("جدید", callback_data=f"regstatus_{key}_{ref}_new"),
             InlineKeyboardButton("در حال پیگیری", callback_data=f"regstatus_{key}_{ref}_progress")],
            [InlineKeyboardButton("تکمیل‌شده", callback_data=f"regstatus_{key}_{ref}_completed"),
             InlineKeyboardButton("لغوشده", callback_data=f"regstatus_{key}_{ref}_cancelled")]
        ])
        await query.message.reply_text(message + f"\n\nوضعیت پیگیری: {status_labels.get(status, status)}", reply_markup=status_keyboard)
        return

    # --------------------------------------------------
    # تأیید اولیه حذف دانش‌آموز
    # --------------------------------------------------
    if data.startswith("askdel_"):
        try:
            action, key, index, tag = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات حذف نامعتبر است.")
            return

        users = db.get(key, [])
        index = resolve_record(users, index, tag)

        if index is None:
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد یا دکمه قدیمی است؛ لیست را دوباره باز کنید.")
            return

        user = users[index]
        name = user.get("name", "بدون نام")

        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ بله، حذف کن",
                    callback_data=f"confirmdel_{key}_{record_ref(index, user)}"
                ),
                InlineKeyboardButton(
                    "❌ خیر",
                    callback_data="cancel"
                )
            ]
        ]

        await query.edit_message_text(
            f"آیا مطمئنی دانش‌آموز «{name}» حذف شود؟",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # --------------------------------------------------
    # حذف قطعی یک دانش‌آموز
    # --------------------------------------------------
    if data.startswith("confirmdel_"):
        try:
            action, key, index, tag = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات حذف نامعتبر است.")
            return

        users = db.get(key, [])
        index = resolve_record(users, index, tag)

        if index is None:
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد یا دکمه قدیمی است؛ لیست را دوباره باز کنید.")
            return

        users.pop(index)
        db[key] = users

        await save_db_and_backup(db)

        # اطلاع‌رسانی حذف به صورت پاپ‌آپ (اختیاری)
        # تعیین عنوان فارسی برای منو
        title_fa = {
            "monthly_plan": "طرح ماهانه",
            "psychology_session": "تک‌جلسه روانشناسی تحصیلی",
            "analysis_session": "تک‌جلسه آنالیز تخصصی",
            "single_session": "طرح تک‌جلسه قدیمی",
            "free_analysis": "طرح تماس رایگان و آنالیز تخصصی",
        }.get(key, key)

        # بازگشت به پنل مدیریت همان بخش
        kb = [
            [InlineKeyboardButton("مشاهده اسامی افراد",
                                  callback_data=f"list_{key}_0")],
            [InlineKeyboardButton("حذف دانش‌آموز خاص",
                                  callback_data=f"delselect_{key}_0")],
            [InlineKeyboardButton(
                "حذف لیست ⚠️", callback_data=f"clearall_{key}")]
        ]

        await query.edit_message_text(
            f"✅ حذف انجام شد.\nمدیریت {title_fa}:",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

    # --------------------------------------------------
    # درخواست حذف کل لیست
    # --------------------------------------------------
    if data.startswith("clearall_"):
        try:
            action, key = parse_key_callback(data)
        except ValueError:
            await query.edit_message_text("اطلاعات حذف لیست نامعتبر است.")
            return

        title = {
            "monthly_plan": "طرح ماهانه",
            "psychology_session": "تک‌جلسه روانشناسی تحصیلی",
            "analysis_session": "تک‌جلسه آنالیز تخصصی",
            "single_session": "طرح تک‌جلسه قدیمی",
            "free_analysis": "طرح تماس رایگان و آنالیز تخصصی",
        }.get(key, key)

        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ بله، کل لیست حذف شود",
                    callback_data=f"doclear_{key}"
                ),
                InlineKeyboardButton(
                    "❌ خیر",
                    callback_data="cancel"
                )
            ]
        ]

        await query.edit_message_text(
            f"⚠️ آیا مطمئنی تمام افراد ثبت‌نام‌شده در «{title}» حذف شوند؟",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # --------------------------------------------------
    # حذف کل لیست
    # --------------------------------------------------
    if data.startswith("doclear_"):
        try:
            action, key = parse_key_callback(data)
        except ValueError:
            await query.edit_message_text("اطلاعات حذف لیست نامعتبر است.")
            return

        if key not in db:
            await query.edit_message_text("این طرح در دیتابیس وجود ندارد.")
            return

        db[key] = []

        await save_db_and_backup(db)

        await query.edit_message_text(
            "✅ کل لیست این طرح با موفقیت حذف شد."
        )
        return

    # --------------------------------------------------
    # لغو عملیات
    # --------------------------------------------------
    if data == "cancel":
        await query.edit_message_text("❌ عملیات لغو شد.")
        return

    logger.info(f"Unknown callback data ignored: {data[:64]}")


def read_uploaded_db(path):
    """Parse and validate an uploaded database; raise ValueError if unusable."""
    with open(path, "r", encoding="utf-8-sig") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("database root must be a JSON object")
    keys = [key for key in LEGACY_DB_KEYS + NEW_DB_KEYS if key in data]
    if not keys:
        raise ValueError("no known registration lists found")
    for key in keys:
        if not isinstance(data[key], list) or not all(isinstance(row, dict) for row in data[key]):
            raise ValueError(f"{key} must be a list of objects")
    files = data.get(full_backup.KEY, {})
    if not isinstance(files, dict) or not all(isinstance(v, dict) for v in files.values()):
        raise ValueError("invalid bot settings section")
    return normalize_database(data)


async def try_admin_media_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """ادمینی که «پاسخ در ربات» را فعال کرده، می‌تواند رسانه یا فایل هم به‌عنوان پاسخ بفرستد."""
    admin = update.effective_user
    if not admin or not is_admin(admin.id):
        return False
    pending_id = anon_store.get_pending_reply(admin.id)
    if not pending_id:
        return False
    record = anon_store.get_message(pending_id) or {}
    if record.get("mode") == "group":
        return False
    if record.get("status") != "sent":
        await release_reply(context.bot, admin.id)
        await update.effective_message.reply_text("پیام موردنظر پیدا نشد یا دیگر قابل پاسخ نیست.")
        return True
    source = (update.effective_chat.id, update.effective_message.message_id)
    if await deliver_reply(context.bot, admin, pending_id, "bot", source=source):
        await update.effective_message.reply_text(
            "✅ پاسخ با موفقیت برای فرستنده ارسال شد.", reply_markup=get_admin_keyboard(admin.id))
    else:
        await update.effective_message.reply_text(
            "❌ ارسال پاسخ ناموفق بود. می‌توانید دوباره تلاش کنید یا «لغو پاسخ» را بزنید.")
    return True


async def handle_db_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # جایگزینی دیتابیس فقط برای ادمین‌ها (مالک و ادمین‌های اضافه‌شده).
    if not is_admin(update.effective_user.id):
        return

    if not update.message.document:
        return

    # فایلِ پیام همگانی نباید به‌عنوان بک‌آپ خوانده شود.
    if await collect_broadcast_item(update, context):
        return

    from_button = context.user_data.get("awaiting_backup_upload") is True
    filename = update.message.document.file_name or ""
    # فایل json (از جمله database.json با اطلاعات همهٔ ثبت‌نام‌ها) هرگز به‌عنوان پاسخ یا پیام ناشناس ارسال نمی‌شود.
    if not from_button and not filename.lower().endswith(".json"):
        # فایلِ پاسخ به پیام ناشناس، یا پیام ناشناسِ خودِ ادمین، نباید به‌عنوان بک‌آپ خوانده شود.
        if await try_admin_media_reply(update, context):
            return
        if context.user_data.get("waiting_for_anonymous_message"):
            await handle_anonymous_media(update, context)
            return

    # از مسیر دکمهٔ آپلود هر فایل json پذیرفته می‌شود (گوشی‌ها گاهی نام را عوض می‌کنند)؛
    # بدون دکمه فقط دقیقاً database.json، آن هم پس از تأیید.
    if from_button and not filename.lower().endswith(".json"):
        await update.message.reply_text("❌ فقط فایل ‎.json قابل قبول است. دوباره بفرستید یا «بازگشت» را بزنید.")
        return
    if not from_button and filename != DB_FILE:
        await update.message.reply_text(
            f"❌ فقط فایل {DB_FILE} قابل قبول است. برای فایل با نام دیگر، از "
            f"«{BACKUP_PANEL_BUTTON}» دکمهٔ «آپلود فایل بک‌آپ» را بزنید.")
        return
    size = getattr(update.message.document, "file_size", None)
    if isinstance(size, int) and size > backup_manager.MAX_DOWNLOAD_BYTES:
        await update.message.reply_text("❌ فایل بزرگ‌تر از ۲۰ مگابایت است و ربات نمی‌تواند دانلودش کند.")
        return

    if not can_manage_admins(update.effective_user.id):
        context.user_data.pop("awaiting_backup_upload", None)
        await update.message.reply_text(SENSITIVE_BACKUP_ONLY)
        return
    file_id = update.message.document.file_id
    if not from_button:
        # یک فایل قدیمیِ فورواردشده نباید بی‌صدا همهٔ ثبت‌نام‌های بعدی را پاک کند.
        token = uuid.uuid4().hex[:12]
        context.user_data["pending_db_upload"] = {"file_id": file_id, "token": token, "at": time.time()}
        current = count_db_records(load_db_safe())
        when = backup_manager.format_time(update.message.forward_origin.date.timestamp()) \
            if getattr(update.message, "forward_origin", None) else "—"
        await update.message.reply_text(
            f"⚠️ این فایل جایگزین کل دیتابیس فعلی ({current} رکورد) می‌شود.\n"
            f"🕒 تاریخ پیام اصلی (اگر فوروارد شده): {when}\n"
            "از نسخهٔ فعلی یک فایل .bak نگه داشته می‌شود. ادامه می‌دهید؟",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ بله، جایگزین کن", callback_data=f"bk_upfile_yes:{token}"),
                InlineKeyboardButton("انصراف", callback_data=f"bk_upfile_no:{token}"),
            ]]))
        return
    await apply_db_upload(context, update.effective_user, file_id, update.message.reply_text)


def load_db_safe() -> dict:
    try:
        return load_db()
    except Exception:  # noqa: BLE001
        return {}


def count_db_records(db: dict) -> int:
    return sum(len(v) for v in db.values() if isinstance(v, list))


async def apply_db_upload(context, admin_user, file_id: str, reply):
    """دانلود، اعتبارسنجی و جایگزینی دیتابیس؛ reply(text, reply_markup=None) پاسخ به ادمین است."""
    temp_path = None
    try:
        f = await context.bot.get_file(file_id)
        # دانلود در مسیر موقت؛ دیتابیس فعلی تا پایان اعتبارسنجی دست‌نخورده می‌ماند.
        fd, temp_path = tempfile.mkstemp(prefix=".upload_", suffix=".json")
        os.close(fd)
        await f.download_to_drive(temp_path)
        try:
            db = read_uploaded_db(temp_path)
        except ValueError as exc:
            logger.error(f"DB upload rejected: {exc}")
            await reply("❌ فایل نامعتبر است؛ دیتابیس فعلی تغییری نکرد.")
            return

        async with _get_backup_lock():
            if os.path.exists(DB_FILE):
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                shutil.copy2(DB_FILE, f"{DB_FILE}.{stamp}.bak")
            # فهرست ادمین‌ها فقط با آپلود مالک عوض می‌شود.
            restore_bundle(db, include_admins=is_owner(admin_user.id))
        backup_manager.unblock_backups()

        done = "✅ دیتابیس جایگزین شد و از نسخهٔ قبلی بکاپ گرفته شد."
        # دیتابیس جدید باید پین شود، وگرنه بازیابی هنگام روشن‌شدن ممکن است نسخهٔ قدیمی را برگرداند.
        if get_backup_group_id() and tg_app is not None:
            done += "\n" + describe_backup_outcome(await run_backup_now("آپلودی"))

        # پیام به ادمین
        context.user_data.pop("awaiting_backup_upload", None)
        await reply(done, reply_markup=get_admin_keyboard(admin_user.id))

        # گزارش به گروه لاگ
        admin_user = admin_user
        admin_name = admin_user.full_name
        admin_username = f"@{admin_user.username}" if admin_user.username else "بدون یوزرنیم"

        monthly_count = len(db.get("monthly_plan", []))
        free_count = len(db.get("free_analysis", []))
        psychology_count = len(db.get("psychology_session", []))
        analysis_count = len(db.get("analysis_session", []))

        log_text = (
            f"🗂 دیتابیس توسط ادمین جایگزین شد.\n\n"
            f"👤 نام ادمین: {admin_name}\n"
            f"🔗 یوزرنیم: {admin_username}\n"
            f"🆔 آیدی: {admin_user.id}\n\n"
            f"📊 آمار فعلی دیتابیس:\n"
            f"طرح ماهانه: {monthly_count}\n"
            f"طرح تماس رایگان و آنالیز تخصصی: {free_count}\n"
            f"تک‌جلسه روانشناسی: {psychology_count}\n"
            f"تک‌جلسه آنالیز: {analysis_count}"
        )

        if get_backup_group_id():
            try:
                await context.bot.send_message(chat_id=get_backup_group_id(), text=log_text)
            except Exception as exc:
                logger.error(f"DB upload log error: {exc}")

    except Exception as e:
        logger.error(f"DB upload error: {e}")
        await reply("❌ خطا در جایگزینی دیتابیس.")
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

# ===== get file id ===== ===== ===== =====


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.voice:
        file_id = update.message.voice.file_id
        await update.message.reply_text(
            f"🎤 فایل‌آیدی این وویس:\n\n<code>{file_id}</code>",
            parse_mode="HTML"
        )

# ------------------ تنظیمات WEBHOOK و FLASK ------------------


PUBLIC_ASSET_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")


@app.route("/static/<path:filename>", methods=["GET"])
def public_asset(filename):
    # فقط تصویرها عمومی‌اند؛ صفحه‌ها فقط از routeهای دارای کنترل نمایش داده می‌شوند.
    if not filename.lower().endswith(PUBLIC_ASSET_EXTENSIONS):
        return "Not found", 404
    return send_from_directory("static", filename)


@app.route("/takhmin", methods=["GET"])
def takhmin_page():
    # Also block stale WebApp buttons and manually opened old links.
    if not is_visible("taraz_tool"):
        return "این ابزار در حال حاضر در دسترس نیست.", 403
    # نسخهٔ کامل (تجربی و ریاضی، با بازهٔ تراز) که با handler ربات هماهنگ است؛
    # templates/takhmin.html قدیمی بود و فقط رشتهٔ تجربی و یک عدد تراز می‌فرستاد.
    return send_from_directory("static", "takhmin.html")


@app.route("/rank", methods=["GET"])
def rank_page():
    # Visibility is enforced at the server route, not only in the keyboard.
    if not is_visible("rank_tool"):
        return "این ابزار در حال حاضر در دسترس نیست.", 403
    return send_from_directory("static", "rank.html")


@app.route("/", methods=["GET"])
def home():
    return {
        "status": "ok",
        "service": "telegram-consultation-bot"
    }, 200


@app.route("/health", methods=["GET"])
def health_check():
    """
    مناسب برای Render Health Check و UptimeRobot.
    """

    if bot_started:
        return {
            "status": "healthy",
            "flask": "running",
            "telegram_bot": "running"
        }, 200

    # متن خطا فقط در لاگ ثبت می‌شود؛ ممکن است جزئیات داخلی یا توکن را شامل شود.
    return {
        "status": "starting_or_error",
        "flask": "running",
        "telegram_bot": "not_ready"
    }, 503


@app.after_request
def _security_headers(resp):
    """هدرهای امنیتی؛ Mini Appها داخل تلگرام وب در iframe باز می‌شوند، پس فقط دامنه‌های تلگرام مجازند."""
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("Content-Security-Policy",
                            "frame-ancestors https://web.telegram.org https://*.telegram.org; object-src 'none'; base-uri 'self'")
    return resp


@app.route("/webhook", methods=["POST"])
def webhook_handler():
    received = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(received.encode(), WEBHOOK_SECRET.encode()):
        return "Forbidden", 403
    if tg_app is None or not bot_loop.is_running() or not updates_ready:
        # حلقهٔ ربات در این پردازش فعال نیست؛ ۵۰۳ می‌دهیم تا تلگرام دوباره تلاش کند.
        logger.error("Webhook received but the bot loop is not running in this process")
        return "Service unavailable", 503
    payload = request.get_json(force=True, silent=True)
    if not isinstance(payload, dict):
        return "Bad request", 400
    update = Update.de_json(payload, tg_app.bot)
    # آپدیت در صف خود ربات قرار می‌گیرد تا آپدیت‌ها پشت‌سرهم و به ترتیب پردازش شوند؛
    # process_update مستقیم آن‌ها را هم‌زمان اجرا می‌کرد و فرم‌های دوباره‌ارسال‌شده دو بار ثبت می‌شدند.
    future = asyncio.run_coroutine_threadsafe(tg_app.update_queue.put(update), bot_loop)
    try:
        future.result(timeout=10)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Could not queue update: {exc}")
        return "Service unavailable", 503
    return "OK", 200


async def setup_bot():
    global bot_started, bot_start_error, updates_ready, backup_task

    try:
        await tg_app.initialize()
        if not tg_app.running:
            await tg_app.start()
        try:  # [exam-integration]
            exam_module.set_bot_username(tg_app.bot.username)
        except Exception:  # noqa: BLE001
            pass

        # بازیابی از آخرین بک‌آپ پین‌شده پیش از پذیرش هر آپدیت؛ وگرنه ثبت‌نام‌های جدید روی دیتابیس
        # خالی می‌نشینند و بعداً بک‌آپ کامل قبلی را از دور خارج می‌کنند.
        if not updates_ready:
            await startup_restore()
            broadcast.reset_user_cache()
            broadcast.mark_interrupted()
            updates_ready = True

        await tg_app.bot.set_webhook(
            url=WEBHOOK_URL,
            secret_token=WEBHOOK_SECRET,
            allowed_updates=Update.ALL_TYPES
        )

        bot_started = True
        bot_start_error = None

        # بک‌آپ دوره‌ای (ارسال + پین)؛ فاصله و روشن/خاموش بودن هر دور از تنظیمات خوانده می‌شود.
        if backup_task is None:
            backup_task = asyncio.create_task(backup_manager.scheduler_loop(backup_tick))

        logger.info("✅ Telegram bot initialized successfully.")
        logger.info(f"✅ Webhook set to: {WEBHOOK_URL}")

    except Exception as e:
        bot_started = False
        bot_start_error = str(e).replace(TOKEN, "***") if TOKEN else str(e)

        logger.error(f"❌ Bot startup error: {bot_start_error}")
        raise


async def setup_bot_with_retry():
    """اگر راه‌اندازی (مثلاً به‌خاطر قطعی لحظه‌ای شبکه) شکست بخورد، با فاصلهٔ فزاینده دوباره تلاش می‌کند."""
    delay = 5
    while True:
        try:
            await setup_bot()
            return
        except Exception:  # noqa: BLE001 - جزئیات در setup_bot لاگ شده است
            logger.info(f"Retrying bot startup in {delay} seconds")
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)


def start_bot_loop():
    # حلقه همیشه اجرا می‌ماند؛ شکست راه‌اندازی دیگر thread ربات را نمی‌کشد.
    asyncio.set_event_loop(bot_loop)
    bot_loop.create_task(setup_bot_with_retry())
    bot_loop.run_forever()


def shutdown_bot(timeout: float = 45):
    """خاموشی منظم: آپدیت‌های صف پردازش می‌شوند و سپس ربات بسته می‌شود (از gunicorn worker_exit)."""
    if tg_app is None or not bot_loop.is_running():
        return

    async def _stop():
        if tg_app.running:
            await tg_app.stop()
        # بک‌آپ زمان‌بندی‌شدهٔ تغییرات آخر پیش از خاموشی فرستاده می‌شود.
        if _pending_backup_task is not None and not _pending_backup_task.done():
            _pending_backup_task.cancel()
            await flush_pinned_backup()
        await tg_app.shutdown()

    try:
        asyncio.run_coroutine_threadsafe(_stop(), bot_loop).result(timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Bot shutdown error: {exc}")


async def handle_all_webapp_data(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """
    تشخیص می‌دهد اطلاعات WebApp مربوط به
    تخمین رتبه است یا تخمین تراز.
    """

    if not update.message or not update.message.web_app_data:
        return

    raw_data = update.message.web_app_data.data

    # ---------------------------------------------
    # اطلاعات WebApp رتبه
    # ---------------------------------------------

    try:
        parsed = json.loads(raw_data)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("type") == "rank":
        if not is_visible("rank_tool"):
            await update.message.reply_text("این ابزار در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        await handle_rank_webapp_data(update, context)
        return

    # ---------------------------------------------
    # در غیر این صورت → تخمین تراز
    # ---------------------------------------------

    if not is_visible("taraz_tool"):
        await update.message.reply_text("این ابزار در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
        return

    await handle_takhmin_webapp_data(update, context)

async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    """خطای مدیریت‌نشده: لاگ کامل و یک پیام کوتاه به کاربر تا بی‌پاسخ نماند."""
    logger.error("Unhandled error while processing an update", exc_info=context.error)
    if not isinstance(update, Update):
        return
    try:
        if update.callback_query:
            await update.callback_query.answer("خطایی رخ داد؛ لطفاً دوباره تلاش کنید.", show_alert=True)
        elif update.effective_chat and update.effective_chat.type == "private" and update.effective_message:
            await update.effective_message.reply_text("خطایی رخ داد؛ لطفاً دوباره تلاش کنید یا /start را بزنید.")
    except Exception:  # noqa: BLE001
        pass


class _AdminOnlyFilter(filters.MessageFilter):
    """فیلتر پویا: فقط پیام ادمین‌ها (از جمله ادمین‌هایی که بعد از شروع ربات اضافه می‌شوند)."""

    def filter(self, message):
        return bool(message.from_user) and is_admin(message.from_user.id)


def _register_handlers(application):
    # فقط پیام‌های تازه؛ در PTB 21 پیام ویرایش‌شده هم به این handlerها می‌رسد و update.message در آن None است.
    PRIVATE_NEW = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE

    # ثبت کاربران برای پیام همگانی (پیش از همهٔ هندلرها)
    application.add_handler(TypeHandler(Update, track_user), group=-1)

    # دستور /start فقط در پیوی
    application.add_handler(CommandHandler("start", start, filters=PRIVATE_NEW))

    # هر کاربر می‌تواند شناسهٔ عددی خودش را بگیرد تا مالک او را ادمین کند
    application.add_handler(CommandHandler("myid", my_id, filters=PRIVATE_NEW))

    # سایر دستورها فقط در پیوی
    application.add_handler(MessageHandler(
        PRIVATE_NEW & filters.COMMAND, handle_other_command
    ))

    # پیام‌های متنی و دکمه‌های ReplyKeyboard فقط در پیوی
    application.add_handler(MessageHandler(
        PRIVATE_NEW & filters.TEXT & ~filters.COMMAND, handle_text
    ))

    # فایل‌های ادمین باید پیش از handler رسانه ثبت شوند، وگرنه هرگز اجرا نمی‌شود.
    application.add_handler(MessageHandler(
        PRIVATE_NEW & _AdminOnlyFilter() & filters.Document.ALL, handle_db_upload
    ))

    # رسانه‌های پیام ناشناس؛ copy_message متادیتای فرستنده را منتقل نمی‌کند.
    anonymous_media_filter = (
        filters.PHOTO | filters.VIDEO | filters.Document.ALL | filters.VOICE |
        filters.AUDIO | filters.ANIMATION | filters.Sticker.ALL
    )
    application.add_handler(MessageHandler(
        PRIVATE_NEW & anonymous_media_filter, handle_anonymous_media
    ))

    # ویدیو‌مسیج، لوکیشن و... فقط برای پیام همگانی
    application.add_handler(MessageHandler(
        PRIVATE_NEW & _AdminOnlyFilter()
        & (filters.VIDEO_NOTE | filters.LOCATION | filters.CONTACT | filters.POLL), handle_broadcast_media
    ))

    # پاسخ ادمین به پیام ناشناس داخل گروه
    application.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.UpdateType.MESSAGE & filters.REPLY & ~filters.COMMAND, handle_group_reply
    ))

    # دادهٔ WebApp فقط در پیوی
    application.add_handler(MessageHandler(
        PRIVATE_NEW & filters.StatusUpdate.WEB_APP_DATA, handle_all_webapp_data
    ))

    # بررسی عضویت کانال و گروه
    application.add_handler(ChatMemberHandler(
        on_membership_update, ChatMemberHandler.CHAT_MEMBER
    ))

    # Callbackهای پنل ادمین و پاسخ پیام ناشناس
    application.add_handler(CallbackQueryHandler(callback_handler))

    application.add_error_handler(handle_error)


class PerUserUpdateProcessor(BaseUpdateProcessor):
    """آپدیت‌های هر کاربر به ترتیب و یکی‌یکی؛ کاربران مختلف هم‌زمان.

    با پردازش کاملاً هم‌زمان، فرمی که دو بار پشت سر هم ارسال می‌شد دو بار ثبت می‌شد؛ با پردازش کاملاً
    ترتیبی، یک کار کند (مثلاً ارسال بک‌آپ) همهٔ کاربران را منتظر می‌گذاشت.
    """

    def __init__(self, max_concurrent_updates: int):
        super().__init__(max_concurrent_updates)
        self._locks: dict = {}
        self._users: dict = {}

    @staticmethod
    def _key(update):
        if isinstance(update, Update):
            if update.effective_user:
                return ("user", update.effective_user.id)
            if update.effective_chat:
                return ("chat", update.effective_chat.id)
        return None

    async def do_process_update(self, update, coroutine):
        key = self._key(update)
        if key is None:
            await coroutine
            return
        lock = self._locks.setdefault(key, asyncio.Lock())
        self._users[key] = self._users.get(key, 0) + 1
        try:
            async with lock:
                await coroutine
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                self._users.pop(key, None)
                self._locks.pop(key, None)

    async def initialize(self):
        pass

    async def shutdown(self):
        pass


# ------------------ آزمون آنلاین (exam/، راهنما: EXAM_GUIDE.md) ------------------  # [exam-integration]
EXAM_REPORT_GROUP_ID = env_int("EXAM_REPORT_GROUP_ID")


def _exam_url(path: str = "") -> str:
    return f"{BASE_URL}/exam{path}" if BASE_URL.startswith("https://") else ""


def _run_on_bot_loop(coro, what: str):
    """از نخ Flask یک کار تلگرامی را روی حلقهٔ ربات اجرا می‌کند و خطایش را لاگ می‌کند."""
    if tg_app is None or not bot_loop.is_running():
        coro.close()
        return
    future = asyncio.run_coroutine_threadsafe(coro, bot_loop)

    def _done(fut):
        if not fut.cancelled() and fut.exception():
            logger.warning(f"[exam] {what} failed: {fut.exception()}")
    future.add_done_callback(_done)


def _exam_notify(tg_id: int, text: str, attempt_id: str):
    if tg_app is None:
        return
    url = _exam_url(f"?attempt={attempt_id}")
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("📊 کارنامهٔ کامل و پاسخ‌نامه", web_app=WebAppInfo(url=url))]]) if url else None
    _run_on_bot_loop(tg_app.bot.send_message(chat_id=tg_id, text=text, reply_markup=markup), "result message")


def _exam_report(attempt: dict, result: dict):
    """خلاصهٔ نتیجهٔ کاربران تلگرام برای گروه مشاوران (اختیاری؛ EXAM_REPORT_GROUP_ID)."""
    if not EXAM_REPORT_GROUP_ID or not attempt.get("tg_id") or tg_app is None:
        return
    weak = "، ".join(w["label"] for w in result.get("weak_topics", [])) or "—"
    text = (f"🧪 نتیجهٔ آزمون آنلاین\nنام: {attempt.get('user_name') or '—'}\nآیدی تلگرام: {attempt['tg_id']}\n"
            f"آزمون: {attempt.get('title')}\nدرصد: {result['percent']}٪ (درست {result['correct']}، غلط {result['wrong']}، "
            f"نزده {result['blank']})\nمباحث ضعیف: {weak}")
    _run_on_bot_loop(tg_app.bot.send_message(chat_id=EXAM_REPORT_GROUP_ID, text=text), "group report")


exam_module.init_exam(app, notify=_exam_notify, is_admin=is_admin, on_result=_exam_report,
                      allow_guest_default=False)  # مهمان وب در کنار ربات خاموش است تا قفل عضویت دور زده نشود


async def open_online_exam(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_visible("online_exam"):
        await send_msg(update, "section_unavailable", reply_markup=get_main_menu_keyboard())
        return
    if not is_admin(update.effective_user.id) and not await check_member(update, context):
        return
    url = _exam_url()
    if not url:
        logger.warning("[exam] BASE_URL must be an https URL for the exam Mini App")
        await update.message.reply_text("این بخش هنوز توسط مدیر تنظیم نشده است.")
        return
    await send_msg(update, "exam_prompt", reply_markup=InlineKeyboardMarkup(
        [[InlineKeyboardButton("ورود به آزمون آنلاین 📝", web_app=WebAppInfo(url=url))]]))


async def show_exam_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text("اجازه دسترسی ندارید.")
        return
    try:
        exam_module.ensure_ready()
        st = exam_module.store.stats()
    except Exception as exc:  # noqa: BLE001
        logger.error(f"[exam] stats failed: {exc}")
        await update.message.reply_text("خواندن آمار آزمون‌ها انجام نشد؛ جزئیات در لاگ ثبت شد.")
        return
    text = ("📝 آزمون آنلاین\n\n"
            f"سؤال فعال: {st['active_questions']} از {st['questions']}\n"
            f"آزمون تحویل‌شده: {st['attempts']} (۲۴ ساعت گذشته: {st['attempts_24h']})\n"
            f"شرکت‌کننده: {st['users']}\nآزمون آمادهٔ فعال: {st['exams']}\n\n"
            "افزودن و درون‌ریزی سؤال (اکسل/CSV)، ساخت آزمون آماده، آمار مباحث و خروجی نتایج در پنل زیر است.")
    url = _exam_url("/admin")
    if not url:
        await update.message.reply_text(text + "\n\n⚠️ برای باز شدن پنل، BASE_URL باید یک آدرس https باشد.")
        return
    link = f"{url}#link={exam_module.admin_link_token(user.id, user.full_name or '')}"
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("باز کردن پنل آزمون‌ها", web_app=WebAppInfo(url=url))],
        [InlineKeyboardButton("باز کردن در مرورگر (یک‌بارمصرف، ۱۵ دقیقه)", url=link)],
    ]))



_init_lock = threading.Lock()


def init_bot():
    """اعتبارسنجی تنظیمات، ساخت ربات و شروع حلقهٔ آن (idempotent).

    هم از `python app.py` و هم از `wsgi.py` (gunicorn) صدا زده می‌شود.
    """
    global tg_app
    with _init_lock:
        if tg_app is not None:
            return
        # اعتبارسنجی تنظیمات پیش از ساخت Telegram Application
        if not TOKEN:
            raise ValueError("BOT_TOKEN تنظیم نشده است.")
        if not ADMIN_ID:
            raise ValueError("ADMIN_ID تنظیم نشده است.")
        if not WEBHOOK_URL:
            raise ValueError("WEBHOOK_URL تنظیم نشده است.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", WEBHOOK_SECRET):
            raise ValueError("WEBHOOK_SECRET فقط می‌تواند حروف انگلیسی، رقم، _ و - داشته باشد (حداکثر ۲۵۶).")
        if not BASE_URL.startswith("https://"):
            logger.warning("BASE_URL is empty or not https; Mini App buttons (rank, reshteh) will not work.")

        application = ApplicationBuilder().token(TOKEN).concurrent_updates(PerUserUpdateProcessor(32)).build()
        application.bot_data["check_member_function"] = check_member
        application.bot_data["admin_id"] = ADMIN_ID
        application.bot_data["is_admin_function"] = is_admin
        tg_app = application
        _register_handlers(application)

        logger.info("Bot is running with webhook...")
        threading.Thread(target=start_bot_loop, daemon=True).start()


if __name__ == "__main__":
    # فقط برای توسعهٔ محلی. در محیط واقعی: gunicorn wsgi:app --workers 1 (به DEPLOYMENT_CONFIG.md نگاه کنید)
    logger.warning("Running the Flask development server; use gunicorn (wsgi:app) in production.")
    init_bot()
    app.run(host="0.0.0.0", port=env_int("PORT", 5000))

# if __name__ == "__main__":
#    tg_app.add_handler(CommandHandler("start", start))
#    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
#    tg_app.add_handler(MessageHandler(filters.Document.ALL, handle_db_upload))
#    tg_app.add_handler(CallbackQueryHandler(callback_handler))
#    tg_app.add_handler(ChatMemberHandler(on_membership_update, ChatMemberHandler.CHAT_MEMBER))
#    tg_app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, handle_takhmin_webapp_data))

#
#
#    if not TOKEN:
#        raise ValueError("BOT_TOKEN تنظیم نشده است.")
#
#    print("Bot is running with polling...")
#    tg_app.run_polling(allowed_updates=Update.ALL_TYPES)
#
