"""
Единый парсер свободного ввода дедлайна (текст, в т.ч. расшифрованный из
голоса). Используется во всех местах, где раньше принимался только жёсткий
формат ЧЧ:ММ: утреннее планирование, редактирование задачи, добавление
задачи из "Управления задачами".

Логика: "чем проще, тем лучше" — принимаем разделители : . - или пробел,
слитный ввод (1800, 930), время без минут (18, в 6 вечера — упрощённо как
"18"), "завтра ЧЧ[:ММ]", и явные "нет/без/-" для отсутствия дедлайна.

Если время уже прошло сегодня и не указано "завтра" — считаем, что имелся
в виду следующий день (иначе дедлайн "18:00", поставленный в 20:00,
получился бы в прошлом).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional, Tuple
from zoneinfo import ZoneInfo

NO_DEADLINE_WORDS = {"нет", "без", "-", "none", "no", "отмена"}

# 18:00 / 18.00 / 18-00 / 18 00 / 9:30
_TIME_SEP_RE = re.compile(r"^([01]?\d|2[0-3])[:.\-\s]([0-5]\d)$")
# 1800 / 930 / 0930 — слитно, без разделителя
_TIME_COMPACT_RE = re.compile(r"^([01]?\d|2[0-3])([0-5]\d)$")
# "18", "в 18", "18ч", "18 часов" — время без минут
_HOUR_ONLY_RE = re.compile(r"^(?:в\s*)?([01]?\d|2[0-3])\s*(?:ч|час|часа|часов)?$")
# "завтра", "завтра 10", "завтра в 10:00"
_TOMORROW_RE = re.compile(r"^завтра(?:\s+(?:в\s*)?(.+))?$")

ParseStatus = Literal["ok", "none", "invalid"]


def _parse_hour_minute(text: str) -> Optional[Tuple[int, int]]:
    text = text.strip()
    m = _TIME_SEP_RE.match(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _TIME_COMPACT_RE.match(text)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _HOUR_ONLY_RE.match(text)
    if m:
        return int(m.group(1)), 0
    return None


def _build_datetime(hour: int, minute: int, tz_name: str, force_tomorrow: bool = False) -> Optional[datetime]:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    local_dt = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if force_tomorrow:
        local_dt += timedelta(days=1)
    elif local_dt <= now_local:
        # Время уже прошло сегодня -> считаем, что имелся в виду завтрашний день.
        local_dt += timedelta(days=1)
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def parse_deadline_text(raw: str, tz_name: str) -> Tuple[ParseStatus, Optional[datetime]]:
    """
    Возвращает (status, deadline_utc_naive):
        "none"    — пользователь явно отказался от дедлайна
        "ok"      — распознали, deadline_utc_naive заполнен (naive UTC,
                    как принято во всём остальном коде проекта)
        "invalid" — не смогли распознать формат
    """
    text = raw.strip().lower()
    if not text:
        return "invalid", None
    if text in NO_DEADLINE_WORDS:
        return "none", None

    tomorrow_match = _TOMORROW_RE.match(text)
    if tomorrow_match:
        time_part = tomorrow_match.group(1)
        if not time_part:
            dt = _build_datetime(23, 59, tz_name, force_tomorrow=True)
            return ("ok", dt) if dt else ("invalid", None)
        hm = _parse_hour_minute(time_part)
        if hm is None:
            return "invalid", None
        dt = _build_datetime(hm[0], hm[1], tz_name, force_tomorrow=True)
        return ("ok", dt) if dt else ("invalid", None)

    hm = _parse_hour_minute(text)
    if hm is not None:
        dt = _build_datetime(hm[0], hm[1], tz_name)
        return ("ok", dt) if dt else ("invalid", None)

    return "invalid", None


def parse_time_only(raw: str) -> Tuple[ParseStatus, Optional[Tuple[int, int]]]:
    """
    Для регулярного времени привычки — только часы:минуты, без даты.
    Те же форматы, что и в parse_deadline_text (18:00, 1800, 18 и т.д.),
    плюс "нет/без" — чтобы снять ранее заданное время.
    """
    text = raw.strip().lower()
    if not text:
        return "invalid", None
    if text in NO_DEADLINE_WORDS:
        return "none", None
    hm = _parse_hour_minute(text)
    if hm is None:
        return "invalid", None
    return "ok", hm
