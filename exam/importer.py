"""درون‌ریزی سؤال از فایل CSV، اکسل (xlsx) یا JSON با سرستون‌های فارسی یا انگلیسی."""
from __future__ import annotations

import csv
import io
import json

HEADERS = {
    "id": ["id", "شناسه", "کد"],
    "subject": ["subject", "درس"],
    "topic": ["topic", "مبحث", "فصل", "موضوع"],
    "source": ["source", "منبع", "آزمون", "منبع آزمون", "مؤسسه", "موسسه"],
    "grade": ["grade", "پایه", "مقطع"],
    "field": ["field", "رشته"],
    "difficulty": ["difficulty", "سطح", "سختی", "دشواری", "سطح دشواری"],
    "year": ["year", "سال"],
    "text": ["text", "question", "متن", "متن سوال", "متن سؤال", "صورت سوال", "صورت سؤال", "سوال", "سؤال"],
    "option1": ["option1", "گزینه1", "گزینه۱", "گزینه 1", "گزینه ۱", "الف"],
    "option2": ["option2", "گزینه2", "گزینه۲", "گزینه 2", "گزینه ۲", "ب"],
    "option3": ["option3", "گزینه3", "گزینه۳", "گزینه 3", "گزینه ۳", "ج"],
    "option4": ["option4", "گزینه4", "گزینه۴", "گزینه 4", "گزینه ۴", "د"],
    "option5": ["option5", "گزینه5", "گزینه۵", "گزینه 5", "گزینه ۵"],
    "answer": ["answer", "پاسخ", "جواب", "گزینه درست", "گزینه صحیح", "کلید"],
    "explanation": ["explanation", "پاسخ تشریحی", "توضیح", "تشریحی", "راه حل", "راه‌حل"],
    "image": ["image", "تصویر", "عکس"],
    "active": ["active", "فعال"],
}
TEMPLATE_COLUMNS = ["درس", "مبحث", "منبع", "پایه", "رشته", "سطح", "سال", "متن سؤال",
                    "گزینه ۱", "گزینه ۲", "گزینه ۳", "گزینه ۴", "پاسخ", "پاسخ تشریحی", "تصویر"]


def _norm(header) -> str:
    return str(header or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک").strip().lower()


_LOOKUP = {_norm(alias): field for field, aliases in HEADERS.items() for alias in aliases}


def map_row(row: dict) -> dict:
    out = {}
    for key, value in row.items():
        field = _LOOKUP.get(_norm(key))
        if field and value not in (None, ""):
            out[field] = str(value).strip() if not isinstance(value, (int, float)) else (
                str(int(value)) if float(value).is_integer() else str(value))
    return out


def parse_file(filename: str, data: bytes) -> list[dict]:
    """Rows as question dicts (not yet validated). Raises ValueError for an unreadable file."""
    name = (filename or "").lower()
    if name.endswith(".json"):
        try:
            payload = json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("فایل JSON خوانا نیست") from None
        if isinstance(payload, dict):
            payload = payload.get("questions", [])
        if not isinstance(payload, list):
            raise ValueError("فایل JSON باید فهرستی از سؤال‌ها باشد")
        return [p if "text" in p and "options" in p else map_row(p) for p in payload if isinstance(p, dict)]
    if name.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise ValueError("برای فایل اکسل، بستهٔ openpyxl باید نصب باشد") from None
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise ValueError("فایل اکسل خوانا نیست") from None
        rows = list(wb.active.iter_rows(values_only=True))
        if not rows:
            return []
        headers = [str(h or "") for h in rows[0]]
        return [map_row(dict(zip(headers, r))) for r in rows[1:] if any(c not in (None, "") for c in r)]
    if name.endswith(".csv") or name.endswith(".txt"):
        for encoding in ("utf-8-sig", "cp1256"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("رمزگذاری فایل CSV شناخته نشد؛ آن را با UTF-8 ذخیره کنید")
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return [map_row(r) for r in csv.DictReader(io.StringIO(text), dialect=dialect) if any((v or "").strip() for v in r.values() if isinstance(v, str))]
    raise ValueError("فقط فایل‌های xlsx، csv و json پذیرفته می‌شوند")


def template_csv() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TEMPLATE_COLUMNS)
    writer.writerow(["ریاضی", "مشتق", "کنکور سراسری", "دوازدهم", "تجربی", "متوسط", "1403",
                     "مشتق تابع $f(x)=x^3$ در $x=2$ کدام است؟", "6", "8", "12", "16", "3",
                     "$f'(x)=3x^2$ پس $f'(2)=12$.", ""])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
