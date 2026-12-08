"""Admin-editable bot messages.

Every user-facing message that belongs to a button has a stable key, a title for the
admin panel, and a default text (the original text from the code). Admins can override
a message from the panel; overrides live in a JSON file (``CUSTOM_MESSAGES_FILE``,
default ``custom_messages.json``) so no code change or redeploy is needed.

Placeholders such as ``{plan}`` are replaced by plain string substitution (not
``str.format``), so braces typed by an admin can never crash the bot. Keep the file on
persistent storage, like the other JSON files.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading

logger = logging.getLogger(__name__)
_LOCK = threading.RLock()

MAX_LENGTH = 3000  # Telegram allows 4096; leave room for the panel's own text.

PLACEHOLDER_HELP = {
    "plan": "{plan} = نام طرح",
    "price": "{price} = هزینه (با جداکنندهٔ هزارگان)",
    "consultants": "{consultants} = فهرست مشاوران",
}

# key -> {"title", "default", "placeholders"}
MESSAGES = {
    'welcome': {
        "title": 'پیام خوش\u200cآمدگویی (/start)',
        "placeholders": (),
        "default": 'سلام! به FormulaOne خوش آمدی 🚀\n\nاینجا می\u200cتونی از خدمات آموزشی، مشاوره و ابزارهای مجموعه استفاده کنی.\nهمراهت هستیم تا مسیرت رو هوشمندانه\u200cتر پیش ببری ❤️',
    },
    'intro_fields': {
        "title": 'معرفی رشته\u200cها 📚',
        "placeholders": (),
        "default": 'برای ورود به سامانه معرفی رشته\u200cها، از دکمه زیر استفاده کن:',
    },
    'anonymous_prompt': {
        "title": 'ارسال پیام ناشناس — راهنما',
        "placeholders": (),
        "default": 'پیام خود را ارسال کنید.\n\nپیام شما بدون نمایش نام، یوزرنیم و آیدی به مدیران ارسال می\u200cشود.',
    },
    'anonymous_sent': {
        "title": 'ارسال پیام ناشناس — تأیید ارسال',
        "placeholders": (),
        "default": '✅ پیام ناشناس شما ارسال شد.',
    },
    'taraz_prompt': {
        "title": 'تخمین تراز',
        "placeholders": (),
        "default": 'برای ورود به سامانه تخمین، روی دکمه زیر بزنید:\n\n (درصورت باز نشدن سایت، برای ورود به سایت، از vpn استفاده کنيد.)',
    },
    'rank_prompt': {
        "title": 'تخمین رتبه',
        "placeholders": (),
        "default": 'برای ورود به سامانه تخمین، روی دکمه زیر بزنید:\n\n (درصورت باز نشدن سایت، برای ورود به سایت، از vpn استفاده کنيد.)',
    },
    'consultation_menu': {
        "title": 'طرح\u200cهای مشاوره — منو',
        "placeholders": (),
        "default": 'یکی از طرح\u200cهای مشاوره را انتخاب کنید:',
    },
    'free_analysis_form': {
        "title": 'طرح آنالیز و تماس — فرم',
        "placeholders": (),
        "default": '🚀 درخواست طرح آنالیز و تماس\n\nبرای ثبت درخواست، اطلاعات زیر را در یک پیام ارسال کنید:\nنام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\nاستان و شهر:\nرتبه یا تراز تخمینی:\nهدف و توضیحات تکمیلی:',
    },
    'free_analysis_saved': {
        "title": 'طرح آنالیز و تماس — تأیید ثبت',
        "placeholders": (),
        "default": '✅ درخواست شما ثبت شد و برای بررسی ارسال می\u200cشود.',
    },
    'monthly_intro': {
        "title": 'طرح ماهانه — معرفی و قیمت\u200cها',
        "placeholders": ('consultants',),
        "default": '🚀 پلن\u200cهای مشاوره گروه آموزشی فرمول یک\n\n🥈 طرح استارت\n📞 تماس تلفنی هر ۲ هفته یک\u200cبار\n📝 ۲ آزمون تستی + ۲ آزمون تشریحی در هفته\n📊 پیگیری مستمر و گزارش روزانه\n📚 برنامه شخصی\u200cسازی\u200cشده هر دوهفته یک\u200cبار\n\n🥇 طرح پیت\u200cاستاپ\n📞 تماس تلفنی هفته\u200cای یک\u200cبار\n📝 ۴ آزمون تستی + ۴ آزمون تشریحی در هفته\n📊 پیگیری مستمر و گزارش روزانه\n📚 برنامه شخصی\u200cسازی\u200cشده هفتگی\n\n💎 طرح پل\u200cپوزیشن\n📞 ۸ تماس در ماه: ۶ تماس اجباری شامل ۴ تماس هفتگی و ۲ تماس تحلیل آزمون؛ ۲ تماس اختیاری برای روانشناسی تحصیلی و آنالیز تخصصی تک\u200cدرس\n📝 دسترسی نامحدود به آزمون\u200cساز تستی و تشریحی\n⏳ جلسه اختصاصی تحلیل آزمون و تکنیک\n📊 آنالیز روزانه گزارش کار\n📚 برنامه هفتگی یا متغیر\n🔥 یک تماس تحلیل تک\u200cدرس با فرد دارای بالاترین درصد کنکور در آن درس\n\n💎 مزایای مشترک هر سه طرح: بانک تست فرمول یک، آزمون\u200cساز تستی و تشریحی، تماس بدون محدودیت زمانی تا رفع سؤالات، برنامه متناسب با شرایط و نظارت مستقیم مدیر مشاوره.\n👥 ساختار همکاری: دانش\u200cآموز، مشاور و ناظر.\nتیم تجربی از دانشجویان پزشکی دانشگاه شهید بهشتی و تهران تشکیل شده و مشاوران ریاضی و انسانی از رتبه\u200cهای زیر ۵۰۰ کنکور هستند.\n\nقیمت ماهانه:\nاستارت: ۱,۶۵۰,۰۰۰ تومان\nپیت\u200cاستاپ: ۲,۴۵۰,۰۰۰ تومان\nپل\u200cپوزیشن: ۴,۴۵۰,۰۰۰ تومان\n\nقیمت\u200cها پایه هستند و تخفیف نهایی هنوز تنظیم نشده است.\n\nلیست مشاوران:\n{consultants}\nبا تلاش، هر چیزی ممکن است 👌',
    },
    'monthly_choose': {
        "title": 'طرح ماهانه — انتخاب سطح',
        "placeholders": (),
        "default": 'یکی از سطح\u200cهای طرح ماهانه را انتخاب کنید:',
    },
    'monthly_form': {
        "title": 'طرح ماهانه — فرم ثبت\u200cنام',
        "placeholders": ('plan', 'price'),
        "default": 'طرح {plan} انتخاب شد. هزینه: {price} تومان\n\nلطفاً اطلاعات زیر را در یک پیام ارسال کنید:\nنام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\nاستان و شهر:\nوضعیت و هدف تحصیلی:\nنقاط ضعف یا توضیحات تکمیلی:',
    },
    'session_form': {
        "title": 'تک\u200cجلسه (روانشناسی/آنالیز) — فرم',
        "placeholders": ('plan', 'price'),
        "default": '<b>{plan}</b>\nهزینه: {price} تومان\n\nبرای ثبت درخواست، اطلاعات زیر را در یک پیام ارسال کنید:\nنام و نام خانوادگی:\nمقطع تحصیلی:\nشماره تماس:\nاستان و شهر:\nموضوع یا هدف جلسه:\nتوضیحات تکمیلی:',
    },
    'consultation_saved': {
        "title": 'طرح\u200cهای مشاوره — تأیید ثبت',
        "placeholders": ('plan',),
        "default": '✅ درخواست شما برای «{plan}» ثبت شد.\nاین ثبت به معنی تأیید پرداخت نیست؛ برای هماهنگی و پیگیری از بخش «ارتباط با پشتیبانی» استفاده کنید.',
    },
    'support_prompt': {
        "title": 'ارتباط با پشتیبانی',
        "placeholders": (),
        "default": 'برای ارتباط با پشتیبانی از لینک زیر استفاده کنید:',
    },
    'section_unavailable': {
        "title": 'پیام «بخش در دسترس نیست»',
        "placeholders": (),
        "default": 'این بخش در حال حاضر در دسترس نیست.',
    },
    'back_home': {
        "title": 'پیام بازگشت به صفحه اصلی',
        "placeholders": (),
        "default": 'به صفحه اصلی برگشتید.',
    },
    'duplicate_registration': {
        "title": 'پیام درخواست تکراری',
        "placeholders": (),
        "default": 'شما قبلاً برای این طرح درخواست ثبت کرده\u200cاید و در حال پیگیری است. برای تغییر آن از «ارتباط با پشتیبانی» استفاده کنید.',
    },
}


def _file() -> str:
    return os.getenv("CUSTOM_MESSAGES_FILE", "custom_messages.json")


def _read() -> dict:
    try:
        with open(_file(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.error("[messages] Could not read %s: %s", _file(), exc)
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k in MESSAGES and isinstance(v, str) and v.strip()}


def _write(data: dict) -> None:
    path = _file()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def default(key: str) -> str:
    return MESSAGES[key]["default"]


def get(key: str) -> str:
    """Effective text: the admin's override, else the built-in default."""
    with _LOCK:
        return _read().get(key) or MESSAGES[key]["default"]


def custom_keys() -> set:
    """Keys that currently have an admin override."""
    with _LOCK:
        return set(_read())


def is_custom(key: str) -> bool:
    with _LOCK:
        return key in _read()


def render(key: str, **values) -> str:
    """Effective text with ``{name}`` placeholders replaced (unknown ones are left as typed)."""
    text = get(key)
    for name, value in values.items():
        text = text.replace("{" + name + "}", str(value))
    return text


def set_message(key: str, text: str) -> None:
    """Save an override. Raises KeyError for unknown keys and ValueError for unusable text."""
    if key not in MESSAGES:
        raise KeyError(key)
    clean = (text or "").strip()
    if not clean:
        raise ValueError("empty")
    if len(clean) > MAX_LENGTH:
        raise ValueError("too long")
    with _LOCK:
        data = _read()
        data[key] = clean
        _write(data)


def reset_message(key: str) -> bool:
    """Remove an override (back to the default). Returns whether one existed."""
    if key not in MESSAGES:
        raise KeyError(key)
    with _LOCK:
        data = _read()
        if key not in data:
            return False
        del data[key]
        _write(data)
        return True
