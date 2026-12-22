"""
Настройки в БД (V3/05_Настройки.md, раздел 2). Значения по умолчанию совпадают с таблицей
05 — это проверяет тест test_settings_match_docs. Меняются через админ-канал (этап 2),
до него — утилитой tools/set_setting.py.
"""

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import db
from .config import TEST_TIME_SCALE

DEFAULTS: dict[str, object] = {
    "routing_mode": "hub_only",
    "hub_review_days": None,
    "description_word_threshold": 50,
    "max_additional_question_rounds": 3,
    "max_ai_calls_per_appeal": 0,
    "work_schedule": "Пн–Пт 09:00–18:00",
    "non_working_dates": [],
    "emergency_phone_wait_minutes": 5,
    "feedback_reminder_hours": [24, 72, 144],
    "feedback_auto_close_hours": 168,
    "resolution_returns_max": 1,
    "details_reminder_hours": [24, 72],
    "status_request_cooldown_hours": 24,
    "draft_warning_hours": [24, 44],
    "draft_timeout_hours": 48,
    "draft_retention_days": 30,
    "registered_retention_days": 1095,
    "default_timezone": "Europe/Moscow",
    "hotline_phone": "",
    "max_appeals_per_day": 0,
    "max_description_chars": 0,
    "max_messages_per_hour": 0,
    "help_portal_url": "",
    "approval_reminder_time": "09:30",
    "approval_expiry_hours": 72,
    "report_frequency": "disabled",
    "voice_transcription": True,
}

_cache: dict[str, object] = dict(DEFAULTS)


async def load():
    """Заполняет отсутствующие ключи значениями по умолчанию и читает все в память."""
    async with db.pool().acquire() as conn:
        for key, value in DEFAULTS.items():
            await conn.execute("INSERT INTO settings(key, value) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                               key, value)
        rows = await conn.fetch("SELECT key, value FROM settings")
    _cache.update({r["key"]: r["value"] for r in rows})


def _int_range(lo, hi=None):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or v < lo or (hi is not None and v > hi):
            return f"целое число {lo}–{hi}" if hi is not None else f"целое число от {lo}"
        return None
    return check


def _increasing(v):
    if not isinstance(v, list) or not v or any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in v) \
            or any(b <= a for a, b in zip(v, v[1:])):
        return "строго возрастающий список целых часов"
    return None


# Проверки значений (05 §2). Неверная конфигурация отклоняется, а не применяется.
VALIDATORS = {
    "routing_mode": lambda v: None if v in ("hub_only", "hub_and_departments") else "hub_only или hub_and_departments",
    "description_word_threshold": _int_range(1),
    "max_additional_question_rounds": _int_range(0, 10),
    "max_ai_calls_per_appeal": _int_range(0),
    "emergency_phone_wait_minutes": _int_range(1),
    "draft_warning_hours": _increasing,
    "draft_timeout_hours": _int_range(1),
    "status_request_cooldown_hours": _int_range(0),
    "max_appeals_per_day": _int_range(0),
    "max_description_chars": _int_range(0),
    "max_messages_per_hour": _int_range(0),
}


def word_threshold() -> int:
    """Порог подробного описания; при отсутствии или неверном значении — 50 (T95)."""
    v = get("description_word_threshold")
    return v if VALIDATORS["description_word_threshold"](v) is None else 50


async def set_value(key: str, value):
    if key not in DEFAULTS:
        raise KeyError(f"Неизвестная настройка {key}")
    error = VALIDATORS.get(key, lambda v: None)(value)
    if error:
        raise ValueError(f"{key}: {error}")
    await db.pool().execute(
        "INSERT INTO settings(key, value, changed_at) VALUES ($1, $2, now()) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, changed_at = now()", key, value)
    _cache[key] = value


def get(key: str):
    return _cache.get(key, DEFAULTS.get(key))


def hours(value: float) -> timedelta:
    """Длительность в часах с учётом ускорения тестового режима."""
    return timedelta(seconds=float(value) * 3600 / TEST_TIME_SCALE)


def minutes(value: float) -> timedelta:
    return timedelta(seconds=float(value) * 60 / TEST_TIME_SCALE)


_DAYS = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}


def is_working_time(now: datetime | None = None) -> bool:
    """Рабочее ли время хаба по настройке work_schedule («Пн–Пт 09:00–18:00»)."""
    tz = ZoneInfo(str(get("default_timezone") or "Europe/Moscow"))
    now = (now or datetime.now(tz)).astimezone(tz)
    if now.strftime("%d.%m.%Y") in (get("non_working_dates") or []):
        return False
    m = re.match(r"\s*(\w\w)\s*[–-]\s*(\w\w)\s+(\d\d):(\d\d)\s*[–-]\s*(\d\d):(\d\d)", str(get("work_schedule") or ""))
    if not m:
        return True
    d1, d2 = _DAYS.get(m.group(1).lower(), 0), _DAYS.get(m.group(2).lower(), 4)
    start = int(m.group(3)) * 60 + int(m.group(4))
    end = int(m.group(5)) * 60 + int(m.group(6))
    minute = now.hour * 60 + now.minute
    return d1 <= now.weekday() <= d2 and start <= minute < end


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)
