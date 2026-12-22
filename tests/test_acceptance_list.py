"""Сторож: у каждой проверки этапа 1 из V3/08 есть тест, а перенесённое на этап 3 названо с причиной."""

import re
import unittest

from tests.harness import ROOT

DOC = ROOT.parent / "V3" / "08_Приёмка.md"
STAGE1 = ([f"T{i:02d}" for a, b in ((1, 42), (61, 64), (66, 71), (73, 97)) for i in range(a, b + 1)]
          + [f"A21-{i:02d}" for i in range(1, 8)] + [f"A22-{i:02d}" for i in range(1, 10)]
          + [f"A3-{i:02d}" for i in (*range(1, 11), *range(13, 31), 39, 40)])
# Проверяется только с доставкой в каналы и почту (этап 3): на этапе 1 пакеты лежат в очереди.
STAGE3 = {
    "T63": "защищённые ссылки на файлы выдаются при доставке",
    "A3-27": "запрос уточнения от специалиста",
    "A3-28": "автозакрытие после ответа специалиста",
}
# Проверка закрыта тестом в части приёма; вторая половина — на этапе 3.
PARTIAL = {
    "T02": "публикации в привязанной ветке обращения",
    "T30": "смена ведомства",
    "T62": "лимит письма и защищённые ссылки",
    "T66": "перезапуск во время доставки",
    "T68": "запрос уточнения во время интервью",
    "T94": "ошибки доставки в служебной истории",
    "A21-06": "переклассификация после регистрации",
    "A21-07": "ответ «Нет» после решения",
    "A3-14": "публикация и закрытие после доставки",
    "A3-15": "публикация и закрытие после доставки",
}


def tested() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        for name in re.findall(r"def (test_\w+)\(", path.read_text(encoding="utf-8")):
            for a, b in re.findall(r"(?<=_)(t|a21_|a22_|a3_)(\d\d)(?=_)", name):
                out.setdefault(f"{a.rstrip('_').upper()}{'-' if a != 't' else ''}{b}", []).append(name)
    return out


class Coverage(unittest.TestCase):
    def test_every_check_is_covered(self):
        found = tested()
        self.assertEqual([c for c in STAGE1 if c not in found and c not in STAGE3], [])
        self.assertEqual([c for c in STAGE3 if c in found], [])
        self.assertEqual([c for c in (*STAGE3, *PARTIAL) if c not in STAGE1], [])
        self.assertEqual([c for c in PARTIAL if c not in found], [])
        self.assertEqual([c for c in found if c not in STAGE1], [])

    @unittest.skipUnless(DOC.exists(), "нет папки V3")
    def test_checks_exist_in_document(self):
        listed = set(re.findall(r"^\|\s*\**((?:T|A\d+-)\d+)\**\s*\|", DOC.read_text(encoding="utf-8"), re.M))
        self.assertEqual([c for c in STAGE1 if c not in listed], [])
