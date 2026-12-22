"""
Локальные проверки без ИИ: подсчёт слов (V3/02 §1), приветствие без описания, форматы
ответов (дата, телефон, число, сумма), номер обращения.
"""

import re
from calendar import monthrange
from datetime import date, datetime, timedelta

WORD = re.compile(r"[^\W_]+(?:[-‑’'][^\W_]+)*")
GREETINGS = {"привет", "здравствуйте", "здравствуй", "добрый", "день", "вечер", "утро", "доброе", "доброго",
             "хай", "hello", "hi", "салам", "приветствую", "алло", "есть", "кто", "тут", "бот"}
HELLO = {"привет", "здравствуйте", "здравствуй", "добрый", "доброе", "доброго", "хай", "hello", "hi", "салам",
         "приветствую", "алло"}
UNKNOWN_WORDS = {"не знаю", "неизвестно", "мне неизвестно", "не помню", "не могу сказать", "я не знаю", "я не помню"}
REFUSALS = {"не хочу отвечать", "не буду отвечать", "отказываюсь отвечать", "отказываюсь", "не скажу", "не хочу говорить",
            "без комментариев", "не хочу", "не буду", "не дам", "не хочу указывать", "не хочу давать"}
FILLER = {"пожалуйста", "укажите", "какой", "какая", "какие", "какое", "это", "вам", "вас", "ваш", "ваша", "или", "если", "был",
          "была", "были"}
MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр")
MONTH_STEMS = (r"январ[ьяе]\w*", r"феврал\w*", r"март\w*", r"апрел\w*", r"ма[йяе]\b", r"июн\w*", r"июл\w*", r"август\w*",
               r"сентябр\w*", r"октябр\w*", r"ноябр\w*", r"декабр\w*")
RELATIVE = ("сегодня", "вчера", "позавчера", "недел", "месяц", "год", "назад", "утром", "вечером", "ночью",
            "днём", "днем", "смен", "начале", "конце", "середин", "прошл", "на днях", "только что", "сейчас")


def word_count(text: str) -> int:
    return len(WORD.findall(text or ""))


def is_greeting_only(text: str) -> bool:
    words = [w.lower() for w in WORD.findall(text or "")]
    return bool(words) and len(words) <= 4 and all(w in GREETINGS for w in words)


def is_hello(text: str) -> bool:
    """Приветствие посреди оформления. «Вечером» или «день» — это ответ, а не приветствие."""
    words = {w.lower() for w in WORD.findall(text or "")}
    return is_greeting_only(text) and bool(words & HELLO)


def _short(text: str) -> str:
    return " ".join(w.lower().replace("ё", "е") for w in WORD.findall(text or ""))


def is_unknown(text: str) -> bool:
    return _short(text) in UNKNOWN_WORDS


def is_refusal(text: str) -> bool:
    """Явный отказ отвечать. Засчитывается только короткая фраза целиком."""
    return _short(text) in REFUSALS


def asks_to_merge(text: str) -> bool:
    return bool(re.search(r"\b(?:это|вс[её])\s+(?:вс[её]\s+|это\s+)?одна\s+(?:и\s+та\s+же\s+)?проблема|объедини", text or "", re.I))


def similar(a: str, b: str) -> bool:
    """Совпадение вопросов по составу слов: повтор уже заданного вопроса не задаётся."""
    def stems(t):
        return {w.lower().replace("ё", "е")[:6] for w in WORD.findall(t or "") if len(w) > 2 and w.lower() not in FILLER}
    x, y = stems(a), stems(b)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.6


def wants_anonymity(text: str) -> bool:
    return bool(re.search(r"аноним", text or "", re.I))


def normalize_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", text or "")
    if len(digits) == 11 and digits[0] in "78":
        digits = "7" + digits[1:]
    elif len(digits) == 10 and digits[0] == "9":
        digits = "7" + digits
    else:
        return None
    return f"+7 {digits[1:4]} {digits[4:7]}-{digits[7:9]}-{digits[9:11]}"


def looks_like_date(text: str) -> bool:
    low = (text or "").lower()
    if re.search(r"\b\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?\b", low) or re.search(r"\b\d{1,2}\s+[а-я]+", low):
        return True
    if any(re.search(r"\b" + m, low) for m in MONTHS):
        return True
    return any(r in low for r in RELATIVE) or bool(re.search(r"\b(19|20)\d\d\b", low))


def _day(year: int | None, month: int, day: int) -> str:
    return f"{year:04d}-{month:02d}-{day:02d}" if year else f"--{month:02d}-{day:02d}"


def parse_date(text: str, said_at: datetime, tz_name: str = "", tz_source: str = "") -> dict | None:
    """Дата с точностью сотрудника (03 §4): интервал from–to в ISO 8601. Неизвестный год или день
    не придумывается (год опущен: --12-09), «в сентябре» — интервал. Относительная дата
    отсчитывается от времени сообщения said_at в местном времени."""
    low = (text or "").lower().replace("ё", "е")
    base = {"raw": text, "said_at": said_at.isoformat(timespec="minutes"), "tz": tz_name, "tz_source": tz_source}

    def exact(d: date, precision="day", end: date | None = None):
        return {**base, "precision": precision, "from": d.isoformat(), "to": (end or d).isoformat(), "year_known": True}

    def span(year, month, first, last, precision):
        return {**base, "precision": precision, "from": _day(year, month, first), "to": _day(year, month, last),
                "year_known": bool(year)}

    today = said_at.date()
    for word, back in (("позавчера", 2), ("вчера", 1), ("сегодня", 0)):
        if re.search(rf"\b{word}\b", low):
            return exact(today - timedelta(days=back))
    m = re.search(r"\b(\d{1,2})\s+(?:дня|дней|день)\s+назад", low)
    if m:
        return exact(today - timedelta(days=int(m.group(1))))
    if re.search(r"(?:на\s+)?прошлой\s+недел", low):
        monday = today - timedelta(days=today.weekday() + 7)
        return exact(monday, "week", monday + timedelta(days=6))
    m = re.search(r"\b(\d{1,2})[./-](\d{1,2})(?:[./-](\d{4}|\d{2}))?\b", low)
    day = month = year = None
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else None
        year = year + 2000 if year is not None and year < 100 else year
    else:
        for i, stem in enumerate(MONTH_STEMS, 1):
            m = re.search(rf"(?:\b(\d{{1,2}})\s+)?\b{stem}(?:\s+(\d{{4}}))?", low)
            if m:
                month, day = i, int(m.group(1)) if m.group(1) else None
                year = int(m.group(2)) if m.group(2) else None
                break
    if month is None:
        m = re.search(r"\b((?:19|20)\d\d)\b", low)
        return exact(date(int(m.group(1)), 1, 1), "year", date(int(m.group(1)), 12, 31)) if m else None
    if not 1 <= month <= 12:
        return None
    last = monthrange(year or 2024, month)[1]
    if day is not None:
        return span(year, month, day, day, "day") if 1 <= day <= last else None
    for word, a, b in (("начал", 1, 10), ("середин", 11, 20), ("конц", 21, last)):
        if word in low:
            return span(year, month, a, b, "part")
    return span(year, month, 1, last, "month")


def parse_number(text: str) -> str | None:
    m = re.search(r"-?\d[\d\s]*(?:[.,]\d+)?", text or "")
    if not m:
        return None
    return re.sub(r"\s", "", m.group(0)).replace(",", ".")


def appeal_number(seq: int) -> str:
    return f"ОБР-{seq:06d}"


def problem_label(n: int, title: str) -> str:
    return f"Проблема {n}. {title}"


def count_phrase(n: int, kinds: set) -> str:
    words = {1: "одной", 2: "двух", 3: "трёх", 4: "четырёх", 5: "пяти", 6: "шести", 7: "семи", 8: "восьми"}
    word = words.get(n, str(n))
    if kinds == {"thanks"}:
        return "о благодарности" if n == 1 else f"о {word} благодарностях"
    noun = "проблеме" if n == 1 else "проблемах"
    return f"о {word} {noun}" if n > 1 else "об одной проблеме"
