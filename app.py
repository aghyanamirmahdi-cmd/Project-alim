import os
import json
import logging
import asyncio
import threading
import uuid
import hmac
import secrets
import shutil
import tempfile
from datetime import datetime
from flask import Flask, request, send_from_directory, render_template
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
    Application,
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ChatMemberHandler,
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
)
import anonymous_messages as anon_store
from consultation_plans import (
    MONTHLY_PLANS, SESSION_PLANS, normalize_database, build_registration,
    extract_full_name, LEGACY_DB_KEYS, NEW_DB_KEYS,
    form_error, has_active_registration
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
MONTHLY_INTRO_VIDEO_FILE_ID = os.getenv("MONTHLY_INTRO_VIDEO_FILE_ID", "").strip()

DB_FILE = "database.json"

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


async def save_db_and_backup(data):
    save_db_sync(data)
    if not BACKUP_GROUP_ID:
        logger.warning("[database] BACKUP_GROUP_ID is not configured; local save completed without Telegram backup")
        return
    if tg_app is None:
        logger.warning("[database] Telegram application is not initialized; local save completed without Telegram backup")
        return
    try:
        with open(DB_FILE, "rb") as handle:
            await tg_app.bot.send_document(
                chat_id=BACKUP_GROUP_ID, document=handle,
                caption="📦 نسخه پشتیبان دیتابیس بروزرسانی شد"
            )
    except Exception as exc:
        logger.error(f"Backup Error: {exc}")

# ------------------ هندلرهای ربات ------------------


def get_admin_keyboard():
    """کیبورد پنل ادمین (برای بازگشت بعد از پاسخ/لغو/بازگشت)."""
    return ReplyKeyboardMarkup([[label] for label in ADMIN_PANEL_BUTTONS], resize_keyboard=True)


def keyboard_for(user_id: int):
    """ادمین کیبورد پنل را می‌گیرد؛ سایرین منوی اصلی کاربر را."""
    return get_admin_keyboard() if user_id == ADMIN_ID else get_main_menu_keyboard()


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    context.user_data.clear()  # ریست کردن وضعیت کاربر
    context.user_data["bot_session_id"] = BOT_SESSION_ID

    if user_id == ADMIN_ID:
        anon_store.clear_pending_reply(user_id)
        await update.message.reply_text("خوش آمدید ادمین عزیز. پنل مدیریت:",
                                        reply_markup=get_admin_keyboard())
    else:
        kb = get_main_menu_keyboard()

        await update.message.reply_text("سلام! به FormulaOne خوش آمدی 🚀\n\nاینجا می‌تونی از خدمات آموزشی، مشاوره و ابزارهای مجموعه استفاده کنی.\nهمراهت هستیم تا مسیرت رو هوشمندانه‌تر پیش ببری ❤️",
                                        reply_markup=kb
                                        )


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


async def check_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Require membership in the locked destinations; never use guessed IDs/URLs."""
    user_id = update.effective_user.id
    if user_id == ADMIN_ID:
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
}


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
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("اجازه دسترسی ندارید.")
        return
    await update.message.reply_text(
        "⚙️ مدیریت منو و امکانات FormulaOne\n\n"
        "یک بخش را انتخاب کنید. وضعیت هر دکمه مستقل ذخیره می‌شود؛ مخفی‌کردن منوی مادر،"
        " زیرمنوها را نیز از دسترس خارج می‌کند و وضعیت مستقل آن‌ها حفظ می‌شود.",
        reply_markup=build_menu_management_keyboard()
    )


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

    if user_id != ADMIN_ID:
        ok = await check_member(update, context)
        if not ok:
            return

    await takhmin_handle_webapp_data(update, context)


async def handle_rank_webapp_data(
        update: Update,
        context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if user_id != ADMIN_ID:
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


def clear_user_flow(context: ContextTypes.DEFAULT_TYPE):
    """
    پاک‌کردن وضعیت موقت کاربر بدون حذف bot_session_id.
    """
    session_id = context.user_data.get("bot_session_id")

    context.user_data.clear()

    if session_id is not None:
        context.user_data["bot_session_id"] = session_id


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
)


def is_button_or_command(text: str) -> bool:
    """متن دکمه/دستور است و نباید به‌عنوان پاسخ ناشناس ارسال شود."""
    if text.startswith("/") or text in ADMIN_PANEL_BUTTONS:
        return True
    if text in ("بازگشت", "ثبت اطلاعات", "ارسال پیام ناشناس📨", "طرح تک جلسه🛩", "منو در حال حاضر خالی است"):
        return True
    if any(text == item["label"] for item in MENU_ITEMS.values()):
        return True
    if any(text == plan["name"] for plan in SESSION_PLANS.values()):
        return True
    return any(text == f"{v['name']} — {v['price']:,} تومان" for v in MONTHLY_PLANS.values())


async def handle_other_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id == ADMIN_ID:
        anon_store.clear_pending_reply(ADMIN_ID)
    await restart_required(update, context)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if await restart_required(update, context):
        return

    text = update.message.text.strip()
    user = update.effective_user
    u_id = user.id
    username = f"@{user.username}" if user.username else "بدون یوزرنیم"

    # پاسخ ادمین به پیام ناشناس؛ مقصد فقط از رکورد داخلی معتبر خوانده می‌شود.
    if u_id == ADMIN_ID:
        if text == "لغو پاسخ":
            anon_store.clear_pending_reply(u_id)
            await update.message.reply_text("عملیات پاسخ لغو شد.", reply_markup=get_admin_keyboard())
            return
        pending_id = anon_store.get_pending_reply(u_id)
        if pending_id and is_button_or_command(text):
            # پاسخ در انتظار لغو می‌شود و متن دکمه مسیر عادی خودش را طی می‌کند.
            anon_store.clear_pending_reply(u_id)
            pending_id = None
        if pending_id:
            record = anon_store.get_message(pending_id)
            if not record or record.get("status") != "sent":
                anon_store.clear_pending_reply(u_id)
                await update.message.reply_text("پیام موردنظر پیدا نشد یا دیگر قابل پاسخ نیست.")
                return
            # پیش از ارسال، هدف انتظار مصرف می‌شود تا پاسخ تکراری/اشتباه رخ ندهد.
            target = anon_store.complete_reply(u_id, pending_id)
            if not target:
                await update.message.reply_text("وضعیت پاسخ تغییر کرده است؛ دوباره تلاش کنید.")
                return
            try:
                await context.bot.send_message(
                    chat_id=int(target["user_id"]),
                    text=f"📩 پاسخ مدیر به پیام ناشناس شما:\n\n{text}"
                )
                await update.message.reply_text("✅ پاسخ با موفقیت برای فرستنده ارسال شد.", reply_markup=get_admin_keyboard())
                if target.get("group_chat_id") and target.get("group_message_id"):
                    try:
                        await context.bot.send_message(
                            chat_id=int(target["group_chat_id"]),
                            reply_to_message_id=int(target["group_message_id"]),
                            text="✅ پاسخ مدیر با موفقیت برای فرستنده ارسال شد."
                        )
                    except Exception as notify_error:
                        logger.error(f"Anonymous reply group notification error: {notify_error}")
            except Exception as send_error:
                logger.error(f"Anonymous reply delivery error: {send_error}")
                # در خطای ارسال، رکورد را دوباره برای تلاش مجدد در وضعیت sent قرار می‌دهیم.
                anon_store.restore_pending_reply(u_id, pending_id)
                await update.message.reply_text("❌ ارسال پاسخ ناموفق بود. مقصد ممکن است ربات را Start نکرده یا مسدود کرده باشد؛ می‌توانید دوباره تلاش کنید یا «لغو پاسخ» را بزنید.")
            return

    # ورود مقدار جدید برای قفل عضویت (پس از زدن دکمهٔ ✏️ در پنل)
    if u_id == ADMIN_ID and context.user_data.get("awaiting_membership_input"):
        field = context.user_data["awaiting_membership_input"]
        if is_button_or_command(text):
            context.user_data.pop("awaiting_membership_input", None)
            if text == "بازگشت":
                await update.message.reply_text("تغییر لغو شد.", reply_markup=get_admin_keyboard())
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
                f"✅ {MEMBERSHIP_FIELD_TITLES[field]} ذخیره شد.", reply_markup=get_admin_keyboard())
            await update.message.reply_text(
                membership_status_text(), reply_markup=build_menu_management_keyboard("membership"))
            return

    # Server-side enforcement: old ReplyKeyboard labels cannot bypass visibility.
    label_to_id = {item["label"]: item_id for item_id, item in MENU_ITEMS.items()}
    requested_item = label_to_id.get(text)
    if requested_item and not is_visible(requested_item):
        await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
        return

    # -------------------------
    # ادمین - منوی اصلی
    # -------------------------
    if u_id == ADMIN_ID:
        if text == "مدیریت منو و امکانات":
            await show_menu_management(update, context)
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
        if u_id == ADMIN_ID:
            anon_store.clear_pending_reply(u_id)
        clear_user_flow(context)
        kb = keyboard_for(u_id)

        await update.message.reply_text(
            "به صفحه اصلی برگشتید.",
            reply_markup=kb
        )
        return

    # معرفی رشته‌ها اکنون مستقیماً از منوی اصلی Mini App را باز می‌کند.
    if text == MENU_ITEMS["introduction_fields"]["label"]:
        if not is_visible("introduction_fields"):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        launch_url = f"{BASE_URL}/reshteh"
        await update.message.reply_text(
            "برای ورود به سامانه معرفی رشته‌ها، از دکمه زیر استفاده کن:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("ورود به معرفی رشته‌ها 📚", web_app=WebAppInfo(url=launch_url))]])
        )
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

        await update.message.reply_text(
            "پیام خود را ارسال کنید.\n\n"
            "پیام شما بدون نمایش نام، یوزرنیم و آیدی به مدیران ارسال می‌شود.",
            reply_markup=anonymous_kb
        )
        return

    # -------------------------
    # دریافت پیام ناشناس و ارسال به گروه messages
    # -------------------------
    if context.user_data.get("waiting_for_anonymous_message"):
        clear_user_flow(context)
        if not is_visible("anonymous_message"):
            await update.message.reply_text("ارسال پیام ناشناس در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
            return

        message_id = anon_store.create_message(u_id)
        try:
            sent = await context.bot.send_message(
                chat_id=MESSAGES_GROUP_ID,
                text=f"#پیام_ناشناس\nشناسه داخلی: {message_id[:12]}\n\n{text}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("↩️ پاسخ به فرستنده", callback_data=f"anon_reply:{message_id}")
                ]])
            )
            anon_store.update_delivery(message_id, MESSAGES_GROUP_ID, sent.message_id)

            await update.message.reply_text(
                "✅ پیام ناشناس شما ارسال شد.",
                reply_markup=get_main_menu_keyboard()
            )

        except Exception as e:
            anon_store.delete_message(message_id)
            logger.error(f"Anonymous message error: {e}")

            await update.message.reply_text(
                "❌ ارسال پیام با خطا مواجه شد. دوباره تلاش کنید.",
                reply_markup=get_main_menu_keyboard()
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
        if u_id != ADMIN_ID and not await check_member(update, context):
            return
        if not WEBAPP_URL:
            await update.message.reply_text("این ابزار هنوز توسط مدیر تنظیم نشده است.")
            return

        await update.message.reply_text(
            "برای ورود به سامانه تخمین، روی دکمه زیر بزنید:\n\n (درصورت باز نشدن سایت، برای ورود به سایت، از vpn استفاده کنيد.)",
            reply_markup=get_takhmin_menu_keyboard()
        )
        return

    if text == "تخمین رتبه کنکور ۱۴۰۵ 🔥":
        if not is_visible("rank_tool"):
            await update.message.reply_text("این ابزار در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return

        await update.message.reply_text(
            "برای ورود به سامانه تخمین، روی دکمه زیر بزنید:\n\n (درصورت باز نشدن سایت، برای ورود به سایت، از vpn استفاده کنيد.)",
            reply_markup=get_rank_menu1_keyboard()
        )
        return

    # -------------------------
    # منوی طرح های مشاوره
    # -------------------------
    if text == MENU_ITEMS["consultation_plans"]["label"]:
        if not is_visible("consultation_plans"):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return

        await update.message.reply_text(
            "یکی از طرح‌های مشاوره را انتخاب کنید:",
            reply_markup=get_consultation_plans_keyboard()
        )
        return
    # -------------------------
    # انتخاب طرح
    # -------------------------
    if text == MENU_ITEMS["free_analysis"]["label"]:
        if not is_visible("free_analysis") or not feature_enabled("free_analysis_enabled"):
            await update.message.reply_text("این خدمت در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return
        if has_active_registration(load_db()["free_analysis"], u_id):
            await update.message.reply_text(DUPLICATE_MESSAGE, reply_markup=get_main_menu_keyboard())
            return
        context.user_data["waiting_for_free_analysis_details"] = True
        await update.message.reply_text(
            "🚀 درخواست طرح آنالیز و تماس\n\nبرای ثبت درخواست، اطلاعات زیر را در یک پیام ارسال کنید:\n"
            "نام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\nاستان و شهر:\nرتبه یا تراز تخمینی:\n"
            "هدف و توضیحات تکمیلی:",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True)
        )
        return

    if text == MENU_ITEMS["monthly_plan"]["label"]:
        if not is_visible("monthly_plan"):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_consultation_plans_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return
        if MONTHLY_INTRO_VIDEO_FILE_ID:
            try:
                await update.message.reply_video(video=MONTHLY_INTRO_VIDEO_FILE_ID)
            except Exception as exc:
                logger.error(f"[monthly] Intro video could not be sent: {exc}")
        monthly_intro = (
            "🚀 پلن‌های مشاوره گروه آموزشی فرمول یک\n\n"
            "🥈 طرح استارت\n📞 تماس تلفنی هر ۲ هفته یک‌بار\n📝 ۲ آزمون تستی + ۲ آزمون تشریحی در هفته\n"
            "📊 پیگیری مستمر و گزارش روزانه\n📚 برنامه شخصی‌سازی‌شده هر دوهفته یک‌بار\n\n"
            "🥇 طرح پیت‌استاپ\n📞 تماس تلفنی هفته‌ای یک‌بار\n📝 ۴ آزمون تستی + ۴ آزمون تشریحی در هفته\n"
            "📊 پیگیری مستمر و گزارش روزانه\n📚 برنامه شخصی‌سازی‌شده هفتگی\n\n"
            "💎 طرح پل‌پوزیشن\n📞 ۸ تماس در ماه: ۶ تماس اجباری شامل ۴ تماس هفتگی و ۲ تماس تحلیل آزمون؛ "
            "۲ تماس اختیاری برای روانشناسی تحصیلی و آنالیز تخصصی تک‌درس\n"
            "📝 دسترسی نامحدود به آزمون‌ساز تستی و تشریحی\n⏳ جلسه اختصاصی تحلیل آزمون و تکنیک\n"
            "📊 آنالیز روزانه گزارش کار\n📚 برنامه هفتگی یا متغیر\n🔥 یک تماس تحلیل تک‌درس با فرد دارای بالاترین درصد کنکور در آن درس\n\n"
            "💎 مزایای مشترک هر سه طرح: بانک تست فرمول یک، آزمون‌ساز تستی و تشریحی، تماس بدون محدودیت زمانی تا رفع سؤالات، "
            "برنامه متناسب با شرایط و نظارت مستقیم مدیر مشاوره.\n"
            "👥 ساختار همکاری: دانش‌آموز، مشاور و ناظر.\n"
            "تیم تجربی از دانشجویان پزشکی دانشگاه شهید بهشتی و تهران تشکیل شده و مشاوران ریاضی و انسانی از رتبه‌های زیر ۵۰۰ کنکور هستند.\n\n"
            "قیمت ماهانه:\nاستارت: ۱,۶۵۰,۰۰۰ تومان\nپیت‌استاپ: ۲,۴۵۰,۰۰۰ تومان\nپل‌پوزیشن: ۴,۴۵۰,۰۰۰ تومان\n\n"
            "قیمت‌ها پایه هستند و تخفیف نهایی هنوز تنظیم نشده است.\n\n"
            "لیست مشاوران:\n" + load_consultants_text() + "\nبا تلاش، هر چیزی ممکن است 👌"
        )
        await update.message.reply_text(monthly_intro)
        monthly_item_ids = {
            "start": "monthly_start",
            "pitstop": "monthly_pitstop",
            "pole_position": "monthly_pole_position",
        }
        rows = [
            [f"{v['name']} — {v['price']:,} تومان"]
            for key, v in MONTHLY_PLANS.items()
            if is_visible(monthly_item_ids[key])
        ]
        rows.append(["بازگشت"])
        await update.message.reply_text(
            "یکی از سطح‌های طرح ماهانه را انتخاب کنید:",
            reply_markup=ReplyKeyboardMarkup(rows, resize_keyboard=True)
        )
        return

    monthly_choice = next((k for k, v in MONTHLY_PLANS.items()
                           if text == f"{v['name']} — {v['price']:,} تومان"), None)
    if monthly_choice:
        monthly_item_ids = {
            "start": "monthly_start",
            "pitstop": "monthly_pitstop",
            "pole_position": "monthly_pole_position",
        }
        if not is_visible("monthly_plan") or not is_visible(monthly_item_ids[monthly_choice]):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_consultation_plans_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return
        selected = MONTHLY_PLANS[monthly_choice]
        if has_active_registration(load_db()["monthly_plan"], u_id, selected["name"]):
            await update.message.reply_text(DUPLICATE_MESSAGE, reply_markup=get_consultation_plans_keyboard())
            return
        context.user_data["consultation_registration"] = {
            "category": "monthly_plan", "plan_name": selected["name"],
            "price": selected["price"]
        }
        context.user_data["waiting_for_consultation_details"] = True
        await update.message.reply_text(
            f"طرح {selected['name']} انتخاب شد. هزینه: {selected['price']:,} تومان\n\n"
            "لطفاً اطلاعات زیر را در یک پیام ارسال کنید:\n"
            "نام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\n"
            "استان و شهر:\nوضعیت و هدف تحصیلی:\nنقاط ضعف یا توضیحات تکمیلی:",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True)
        )
        return

    if text in (SESSION_PLANS["psychology_session"]["name"], SESSION_PLANS["analysis_session"]["name"]):
        session_key = "psychology_session" if text == SESSION_PLANS["psychology_session"]["name"] else "analysis_session"
        if not is_visible(session_key):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_consultation_plans_keyboard())
            return
        if u_id != ADMIN_ID and not await check_member(update, context):
            return
        category = session_key
        selected = SESSION_PLANS[category]
        if has_active_registration(load_db()[category], u_id, selected["name"]):
            await update.message.reply_text(DUPLICATE_MESSAGE, reply_markup=get_consultation_plans_keyboard())
            return
        context.user_data["consultation_registration"] = {
            "category": category, "plan_name": selected["name"],
            "price": selected["price"]
        }
        context.user_data["waiting_for_consultation_details"] = True
        await update.message.reply_text(
            f"<b>{selected['name']}</b>\nهزینه: {selected['price']:,} تومان\n\n"
            "برای ثبت درخواست، اطلاعات زیر را در یک پیام ارسال کنید:\n"
            "نام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\n"
            "استان و شهر:\nموضوع یا هدف جلسه:\nتوضیحات تکمیلی:",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True)
        )
        return

    if text == MENU_ITEMS["support"]["label"]:
        if not is_visible("support"):
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
        elif SUPPORT_URL:
            await update.message.reply_text("برای ارتباط با پشتیبانی از لینک زیر استفاده کنید:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("ارتباط با پشتیبانی", url=SUPPORT_URL)]]))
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
            await update.message.reply_text("این بخش در حال حاضر در دسترس نیست.", reply_markup=get_main_menu_keyboard())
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
        error = form_error(text)
        if error:
            await update.message.reply_text(error)
            return
        full_name = extract_full_name(text)
        if not full_name:
            await update.message.reply_text("لطفاً نام و نام خانوادگی را نیز در فرم وارد کنید.")
            return
        db = normalize_database(load_db())
        if has_active_registration(db["free_analysis"], u_id):
            context.user_data.pop("waiting_for_free_analysis_details", None)
            await update.message.reply_text(DUPLICATE_MESSAGE, reply_markup=get_main_menu_keyboard())
            return
        row = build_registration(
            user_id=u_id, username=username, name=full_name, details=text,
            category="free_analysis", plan_name="طرح آنالیز و تماس", price=None
        )
        row["status"] = "new"  # مقدار قدیمی این دسته برای سازگاری با پنل ادمین حفظ می‌شود
        db["free_analysis"].append(row)
        await save_db_and_backup(db)
        context.user_data.pop("waiting_for_free_analysis_details", None)
        await update.message.reply_text("✅ درخواست شما ثبت شد و برای بررسی ارسال می‌شود.", reply_markup=get_main_menu_keyboard())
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
        error = form_error(text)
        if error:
            await update.message.reply_text(error)
            return
        full_name = extract_full_name(text)
        if not full_name:
            await update.message.reply_text("نام و نام خانوادگی در پیام شما مشخص نیست. لطفاً اطلاعات را دوباره با نام کامل ارسال کنید.")
            return
        try:
            entry = build_registration(
                user_id=u_id, username=username, name=full_name, details=text,
                category=selected["category"], plan_name=selected["plan_name"],
                price=selected["price"]
            )
            db = normalize_database(load_db())
            if has_active_registration(db[selected["category"]], u_id, selected["plan_name"]):
                context.user_data.pop("waiting_for_consultation_details", None)
                context.user_data.pop("consultation_registration", None)
                await update.message.reply_text(DUPLICATE_MESSAGE, reply_markup=get_main_menu_keyboard())
                return
            db[selected["category"]].append(entry)
            await save_db_and_backup(db)
        except Exception as exc:
            logger.error(f"Consultation registration error: {exc}")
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
                (TARH1_GROUP_ID or LOG_GROUP_ID or BACKUP_GROUP_ID or ADMIN_ID)
                if selected["category"] == "monthly_plan"
                else (LOG_GROUP_ID or BACKUP_GROUP_ID or ADMIN_ID)
            )
            if not target_group:
                raise RuntimeError("هیچ مقصد گزارش مدیریتی تنظیم نشده است")
            await context.bot.send_message(chat_id=target_group, text=report)
        except Exception as exc:
            # درخواست در دیتابیس ذخیره شده است؛ شکست گزارش نباید ثبت را حذف کند.
            logger.error(f"Consultation admin report error: {exc}")
            await update.message.reply_text("درخواست شما ذخیره شد، اما ارسال گزارش مدیریتی ناموفق بود. تیم پشتیبانی باید آن را از پنل بررسی کند.", reply_markup=get_main_menu_keyboard())
        else:
            await update.message.reply_text(
                f"✅ درخواست شما برای «{selected['plan_name']}» ثبت شد.\n"
                "این ثبت به معنی تأیید پرداخت نیست؛ برای هماهنگی و پیگیری از بخش «ارتباط با پشتیبانی» استفاده کنید.",
                reply_markup=get_main_menu_keyboard()
            )
        context.user_data.pop("waiting_for_consultation_details", None)
        context.user_data.pop("consultation_registration", None)
        return


async def handle_anonymous_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Copy media without forwarding metadata, preserving the anonymous reply route."""
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if await restart_required(update, context):
        return
    if not context.user_data.get("waiting_for_anonymous_message"):
        return
    if not is_visible("anonymous_message"):
        clear_user_flow(context)
        await update.effective_message.reply_text("ارسال پیام ناشناس در حال حاضر غیرفعال است.", reply_markup=get_main_menu_keyboard())
        return
    message_id = anon_store.create_message(user.id)
    try:
        if not MESSAGES_GROUP_ID:
            raise RuntimeError("MESSAGES_GROUP_ID is not configured")
        copied = await context.bot.copy_message(
            chat_id=MESSAGES_GROUP_ID,
            from_chat_id=update.effective_chat.id,
            message_id=update.effective_message.message_id,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("↩️ پاسخ به فرستنده", callback_data=f"anon_reply:{message_id}")
            ]])
        )
        anon_store.update_delivery(message_id, MESSAGES_GROUP_ID, copied.message_id)
        clear_user_flow(context)
        await update.effective_message.reply_text(
            "✅ پیام رسانه‌ای شما به‌صورت ناشناس ارسال شد.",
            reply_markup=get_main_menu_keyboard()
        )
    except Exception as exc:
        anon_store.delete_message(message_id)
        logger.error(f"Anonymous media delivery error: {exc}")
        await update.effective_message.reply_text(
            "❌ ارسال پیام رسانه‌ای ناموفق بود. لطفاً دوباره تلاش کنید.",
            reply_markup=get_main_menu_keyboard()
        )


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


def parse_index_callback(data: str):
    """
    مثال:
    info_monthly_plan_4
    خروجی:
    action = info
    key = monthly_plan
    index = 4
    """
    parts = data.split("_")

    if len(parts) < 3:
        raise ValueError(f"callback_data نامعتبر است: {data}")

    action = parts[0]
    index = int(parts[-1])
    key = "_".join(parts[1:-1])

    return action, key, index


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


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    if query.from_user.id != ADMIN_ID:
        await query.answer("شما اجازه دسترسی به این بخش را ندارید.", show_alert=True)
        return

    data = query.data
    if data.startswith("anon_reply:"):
        message_id = data.split(":", 1)[1]
        record = anon_store.get_message(message_id)
        if not record or record.get("status") != "sent":
            await query.answer("این پیام معتبر نیست یا قبلاً پاسخ داده شده است.", show_alert=True)
            return
        if not anon_store.set_pending_reply(ADMIN_ID, message_id):
            await query.answer("امکان فعال‌سازی پاسخ وجود ندارد.", show_alert=True)
            return
        await query.answer("حالت پاسخ فعال شد.")
        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"✍️ پاسخ به پیام ناشناس {message_id[:12]} را همین‌جا ارسال کنید.\nبرای لغو، دکمه زیر را بزنید یا عبارت «لغو پاسخ» را بفرستید.",
                reply_markup=ReplyKeyboardMarkup([[KeyboardButton("لغو پاسخ")]], resize_keyboard=True)
            )
        except Exception as exc:
            anon_store.clear_pending_reply(ADMIN_ID)
            logger.error(f"Cannot notify admin about anonymous reply: {exc}")
        return

    if data == "anon_reply_cancel":
        anon_store.clear_pending_reply(ADMIN_ID)
        await query.answer("پاسخ لغو شد.")
        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID, text="عملیات پاسخ لغو شد.", reply_markup=get_admin_keyboard()
            )
        except Exception as exc:
            logger.error(f"Cannot restore admin keyboard after cancel: {exc}")
        return

    if data == "menu_cat:membership":
        await query.answer()
        await query.edit_message_text(
            membership_status_text(), reply_markup=build_menu_management_keyboard("membership"))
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
            context.user_data["awaiting_membership_input"] = key
            await query.answer()
            example = "-1001234567890" if key.endswith("_id") else "https://t.me/your_channel"
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"✏️ مقدار جدید «{MEMBERSHIP_FIELD_TITLES[key]}» را بفرستید.\nمثال: {example}\nبرای انصراف «بازگشت» را بزنید.",
                reply_markup=ReplyKeyboardMarkup([["بازگشت"]], resize_keyboard=True),
            )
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
        start_idx = page * page_size
        end_idx = start_idx + page_size
        batch = users[start_idx:end_idx]

        buttons = []

        for i, user in enumerate(batch):
            real_index = start_idx + i
            name = user.get("name", "بدون نام")

            if mode == "list":
                callback_data = f"info_{key}_{real_index}"
            else:
                callback_data = f"askdel_{key}_{real_index}"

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
            index = int(parts[-2])
        except ValueError:
            await query.edit_message_text("شناسه ثبت‌نام نامعتبر است.")
            return
        key = "_".join(parts[1:-2])
        allowed_statuses = {"new", "in_progress", "completed", "cancelled"}
        if status not in allowed_statuses or key not in db:
            await query.edit_message_text("وضعیت یا دسته‌بندی نامعتبر است.")
            return
        records = db.get(key, [])
        if index < 0 or index >= len(records):
            await query.edit_message_text("این ثبت‌نام دیگر وجود ندارد.")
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
            action, key, index = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات دکمه نامعتبر است.")
            return

        users = db.get(key, [])

        if index < 0 or index >= len(users):
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد.")
            return

        user = users[index]

        details = user.get("details", "بدون اطلاعات")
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
        status_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("جدید", callback_data=f"regstatus_{key}_{index}_new"),
             InlineKeyboardButton("در حال پیگیری", callback_data=f"regstatus_{key}_{index}_progress")],
            [InlineKeyboardButton("تکمیل‌شده", callback_data=f"regstatus_{key}_{index}_completed"),
             InlineKeyboardButton("لغوشده", callback_data=f"regstatus_{key}_{index}_cancelled")]
        ])
        await query.message.reply_text(message + f"\n\nوضعیت پیگیری: {status_labels.get(status, status)}", reply_markup=status_keyboard)
        return

    # --------------------------------------------------
    # تأیید اولیه حذف دانش‌آموز
    # --------------------------------------------------
    if data.startswith("askdel_"):
        try:
            action, key, index = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات حذف نامعتبر است.")
            return

        users = db.get(key, [])

        if index < 0 or index >= len(users):
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد.")
            return

        user = users[index]
        name = user.get("name", "بدون نام")

        keyboard = [
            [
                InlineKeyboardButton(
                    "✅ بله، حذف کن",
                    callback_data=f"confirmdel_{key}_{index}"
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
            action, key, index = parse_index_callback(data)
        except (ValueError, IndexError):
            await query.edit_message_text("اطلاعات حذف نامعتبر است.")
            return

        users = db.get(key, [])

        if index < 0 or index >= len(users):
            await query.edit_message_text("این دانش‌آموز دیگر وجود ندارد.")
            return

        deleted_user = users.pop(index)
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
    return normalize_database(data)


async def handle_db_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return

    if not update.message.document:
        return

    if update.message.document.file_name != DB_FILE:
        await update.message.reply_text(f"❌ فقط فایل {DB_FILE} قابل قبول است.")
        return

    temp_path = None
    try:
        f = await update.message.document.get_file()
        # دانلود در مسیر موقت؛ دیتابیس فعلی تا پایان اعتبارسنجی دست‌نخورده می‌ماند.
        fd, temp_path = tempfile.mkstemp(prefix=".upload_", suffix=".json")
        os.close(fd)
        await f.download_to_drive(temp_path)
        try:
            db = read_uploaded_db(temp_path)
        except ValueError as exc:
            logger.error(f"DB upload rejected: {exc}")
            await update.message.reply_text("❌ فایل نامعتبر است؛ دیتابیس فعلی تغییری نکرد.")
            return

        if os.path.exists(DB_FILE):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            shutil.copy2(DB_FILE, f"{DB_FILE}.{stamp}.bak")

        # ذخیرهٔ اتمیک و ارسال بکاپ (در صورت تنظیم بودن گروه)
        await save_db_and_backup(db)

        # پیام به ادمین
        await update.message.reply_text("✅ دیتابیس جایگزین شد و از نسخهٔ قبلی بکاپ گرفته شد.")

        # گزارش به گروه لاگ
        admin_user = update.effective_user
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

        if BACKUP_GROUP_ID:
            try:
                await context.bot.send_message(chat_id=BACKUP_GROUP_ID, text=log_text)
            except Exception as exc:
                logger.error(f"DB upload log error: {exc}")

    except Exception as e:
        logger.error(f"DB upload error: {e}")
        await update.message.reply_text("❌ خطا در جایگزینی دیتابیس.")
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
    return render_template("takhmin.html")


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

    return {
        "status": "starting_or_error",
        "flask": "running",
        "telegram_bot": "not_ready",
        "error": bot_start_error
    }, 503


@app.route("/webhook", methods=["POST"])
def webhook_handler():
    received = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(received.encode(), WEBHOOK_SECRET.encode()):
        return "Forbidden", 403
    if tg_app is None or not bot_loop.is_running():
        # حلقهٔ ربات در این پردازش فعال نیست؛ ۵۰۳ می‌دهیم تا تلگرام دوباره تلاش کند.
        logger.error("Webhook received but the bot loop is not running in this process")
        return "Service unavailable", 503
    update = Update.de_json(request.get_json(force=True), tg_app.bot)
    future = asyncio.run_coroutine_threadsafe(
        tg_app.process_update(update),
        bot_loop
    )

    def _log_failure(fut):
        if not fut.cancelled() and fut.exception():
            logger.error("process_update failed", exc_info=fut.exception())

    future.add_done_callback(_log_failure)
    return "OK", 200


async def setup_bot():
    global bot_started, bot_start_error

    try:
        await tg_app.initialize()
        await tg_app.start()

        await tg_app.bot.set_webhook(
            url=WEBHOOK_URL,
            secret_token=WEBHOOK_SECRET,
            allowed_updates=Update.ALL_TYPES
        )

        bot_started = True
        bot_start_error = None

        logger.info("✅ Telegram bot initialized successfully.")
        logger.info(f"✅ Webhook set to: {WEBHOOK_URL}")

    except Exception as e:
        bot_started = False
        bot_start_error = str(e)

        logger.error(f"❌ Bot startup error: {e}")
        raise


def start_bot_loop():
    asyncio.set_event_loop(bot_loop)
    bot_loop.run_until_complete(setup_bot())
    bot_loop.run_forever()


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

    if '"type": "rank"' in raw_data or '"type":"rank"' in raw_data:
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

def _register_handlers(application):
    # دستور /start فقط در پیوی
    application.add_handler(CommandHandler("start", start, filters=filters.ChatType.PRIVATE))

    # سایر دستورها فقط در پیوی
    application.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.COMMAND, handle_other_command
    ))

    # پیام‌های متنی و دکمه‌های ReplyKeyboard فقط در پیوی
    application.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, handle_text
    ))

    # فایل‌های ادمین باید پیش از handler رسانه ثبت شوند، وگرنه هرگز اجرا نمی‌شود.
    application.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.User(user_id=ADMIN_ID) & filters.Document.ALL, handle_db_upload
    ))

    # رسانه‌های پیام ناشناس؛ copy_message متادیتای فرستنده را منتقل نمی‌کند.
    anonymous_media_filter = (
        filters.PHOTO | filters.VIDEO | filters.Document.ALL | filters.VOICE |
        filters.AUDIO | filters.ANIMATION | filters.Sticker.ALL
    )
    application.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & anonymous_media_filter, handle_anonymous_media
    ))

    # دادهٔ WebApp فقط در پیوی
    application.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.StatusUpdate.WEB_APP_DATA, handle_all_webapp_data
    ))

    # بررسی عضویت کانال و گروه
    application.add_handler(ChatMemberHandler(
        on_membership_update, ChatMemberHandler.CHAT_MEMBER
    ))

    # Callbackهای پنل ادمین و پاسخ پیام ناشناس
    application.add_handler(CallbackQueryHandler(callback_handler))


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

        application = ApplicationBuilder().token(TOKEN).build()
        application.bot_data["check_member_function"] = check_member
        application.bot_data["admin_id"] = ADMIN_ID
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
