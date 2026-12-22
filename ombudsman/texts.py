"""
Тексты бота. Источник — таблицы V3/17_Тексты.md (ключ, текст, кнопки); бот носит его копию
ombudsman/data/17_Тексты.md (тест следит, что копия совпадает). При старте файл читается и
записывается в таблицу texts, сценарий берёт тексты из памяти.

Подстановки — {имя}. Жирный текст в каталоге размечен **…**, это markdown Tag.
"""

import re
from pathlib import Path

DEFAULT_SOURCE = Path(__file__).resolve().parent / "data" / "17_Тексты.md"
_ROW = re.compile(r"^\| ([A-Z_0-9]+) \| (.+?) \| (.+?) \|$", re.M)

_texts: dict[str, tuple[str, str]] = {}


def parse(source: Path = DEFAULT_SOURCE) -> dict[str, tuple[str, str]]:
    rows = _ROW.findall(source.read_text(encoding="utf-8"))
    out = {}
    for key, text, buttons in rows:
        if key in out:
            raise ValueError(f"Повтор ключа текста {key}")
        out[key] = (text.strip(), "" if buttons.strip() == "—" else buttons.strip())
    return out


def load(source: Path = DEFAULT_SOURCE) -> dict[str, tuple[str, str]]:
    global _texts
    _texts = parse(source)
    return _texts


async def store(conn):
    await conn.execute("DELETE FROM texts")
    await conn.executemany("INSERT INTO texts(key, text, buttons) VALUES ($1, $2, $3)",
                           [(k, t, b) for k, (t, b) in _texts.items()])


def fill(template: str, values: dict) -> str:
    """Подстановка за один проход: фигурные скобки в словах сотрудника остаются как есть."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), template)


def t(key: str, **kw) -> str:
    if not _texts:
        load()
    return fill(_texts[key][0], kw)


def buttons(key: str) -> list[str]:
    if not _texts:
        load()
    raw = _texts[key][1]
    return [b.strip() for b in raw.split("·")] if raw else []


def has(key: str) -> bool:
    if not _texts:
        load()
    return key in _texts
