"""Модульные проверки без БД: подписи кнопок, тексты, каталог, ответы ИИ, помощники, сверка с документацией."""

import json
import re
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tests import harness  # noqa: F401 — пути и переменные окружения
from ombudsman import buttons, catalog, settings, texts, xlsx
from ombudsman.ai import validate
from ombudsman.interview import util

ROOT = Path(__file__).resolve().parents[1]
V3 = ROOT.parent / "V3"


class Buttons(unittest.TestCase):
    def test_signed_context_verifies(self):
        ctx = buttons.sign({"action": "list", "sid": "s1", "ver": "3", "v": "0"})
        self.assertTrue(buttons.verify(dict(ctx)))

    def test_tampered_value_rejected(self):
        ctx = buttons.sign({"action": "list", "sid": "s1", "ver": "3", "v": "0"})
        for key, value in (("v", "1"), ("sid", "s2"), ("ver", "4"), ("action", "withdraw")):
            forged = dict(ctx, **{key: value})
            self.assertFalse(buttons.verify(forged), key)

    def test_missing_signature_rejected(self):
        self.assertFalse(buttons.verify({"action": "list"}))

    def test_selected_option_not_signed(self):
        ctx = buttons.sign({"action": "list", "v": "0"})
        self.assertTrue(buttons.verify(dict(ctx, selected_option="x")))


class Texts(unittest.TestCase):
    def test_all_keys_loaded_and_formatted(self):
        table = texts.load()
        self.assertGreater(len(table), 120)
        self.assertIn("Обращение ОБР-000007 зарегистрировано.", texts.t("REGISTERED", appeal_number="ОБР-000007"))

    def test_missing_placeholder_kept_visible(self):
        self.assertIn("{appeal_number}", texts.t("REGISTERED"))

    def test_no_internal_terms_in_user_texts(self):
        for key, (text, _) in texts.load().items():
            for bad in ("ЭКС", "outbox", "LLM", "JSON", "UUID"):
                self.assertNotIn(bad, text, key)


def _book(**changes) -> bytes:
    book = xlsx.read((ROOT / "tests" / "data" / "test_catalog.xlsx").read_bytes())
    for sheet, fn in changes.items():
        fn(book[sheet])
    return xlsx.write(book)


class Catalog(unittest.TestCase):
    def test_test_catalog_parses(self):
        cat = catalog.parse((ROOT / "tests" / "data" / "test_catalog.xlsx").read_bytes())
        self.assertEqual(len(cat.types), 120)
        snap = cat.snapshot()
        self.assertEqual([q["qid"] for q in snap["types"]["7.А"]["questions"]][:2], ["EVENT_DATE", "EVENT_PLACE"])

    def test_broken_file(self):
        with self.assertRaises(catalog.CatalogError) as e:
            catalog.parse(b"not a zip")
        self.assertIn("xlsx", e.exception.errors[0])

    def test_duplicate_code(self):
        def dup(rows):
            rows[2][1] = rows[1][1]
        with self.assertRaises(catalog.CatalogError) as e:
            catalog.parse(_book(Типы=dup))
        self.assertTrue(any("повтор" in err.lower() for err in e.exception.errors), e.exception.errors)

    def test_bad_kind_and_priority(self):
        def bad(rows):
            rows[1][4] = "Претензия"
            rows[1][6] = "Срочный"
        with self.assertRaises(catalog.CatalogError) as e:
            catalog.parse(_book(Типы=bad))
        self.assertGreaterEqual(len(e.exception.errors), 2)

    def test_complaint_without_questions(self):
        def drop(rows):
            first_type = rows[1][0]
            rows[:] = [rows[0]] + [r for r in rows[1:] if r[0] != first_type]
        with self.assertRaises(catalog.CatalogError) as e:
            catalog.parse(_book(Связи=drop))
        self.assertTrue(any("вопрос" in err for err in e.exception.errors), e.exception.errors)

    def test_choice_without_options(self):
        def bad(rows):
            rows[1][2] = "Выбор из списка"
            rows[1][3] = ""
        with self.assertRaises(catalog.CatalogError):
            catalog.parse(_book(Вопросы=bad))

    def test_unknown_department_created_disconnected(self):
        def new_dept(rows):
            rows[1][5] = "NEWDEPT"
        cat = catalog.parse(_book(Типы=new_dept))
        self.assertIn("NEWDEPT", cat.departments)

    def test_new_type_without_code_change(self):
        """Бот не зависит от набора типов: новый тип с вопросами принимается (решение Б8)."""
        def add_type(rows):
            row = list(rows[1])
            row[0], row[1], row[3] = "T999", "13.А", "Новый тип другого отдела"
            rows.append(row)

        def add_link(rows):
            rows.append(["T999", rows[1][1], "1", "Всегда"])
        cat = catalog.parse(_book(Типы=add_type, Связи=add_link))
        self.assertIn("13.А", cat.snapshot()["types"])


class AIValidation(unittest.TestCase):
    MESSAGES = {"m1": "9 декабря директор  толкнул меня. Это видела кассир Лена."}

    def answer(self, **kw):
        base = {"language": "ru", "danger": "none", "danger_reason": "", "topics": [
            {"tid": "t1", "kind": "complaint", "code": "7.А", "code_candidates": ["7.А"], "title": "Действия директора",
             "restatement": "С ваших слов, директор толкнул вас.", "quotes": [{"message": "m1", "text": "директор толкнул меня"}],
             "regulation": None, "danger": "none"}]}
        base["topics"][0].update(kw)
        return json.dumps(base, ensure_ascii=False)

    def test_valid_analysis(self):
        result, err = validate.analysis(self.answer(), {"7.А"}, set(), self.MESSAGES)
        self.assertFalse(err)
        self.assertEqual(result["topics"][0]["quotes"][0]["start"], self.MESSAGES["m1"].index("директор"))

    def test_invented_quote_rejected(self):
        _, err = validate.analysis(self.answer(quotes=[{"message": "m1", "text": "директор избил меня"}]), {"7.А"}, set(),
                                   self.MESSAGES)
        self.assertTrue(err)

    def test_unknown_code_rejected(self):
        _, err = validate.analysis(self.answer(code="99.Я"), {"7.А"}, set(), self.MESSAGES)
        self.assertTrue(err)

    def test_complaint_restatement_gets_from_your_words(self):
        result, _ = validate.analysis(self.answer(restatement="Директор толкнул сотрудника."), {"7.А"}, set(), self.MESSAGES)
        self.assertEqual(result["topics"][0]["restatement"], "С ваших слов, директор толкнул сотрудника.")

    def test_json_in_fence_accepted(self):
        result, err = validate.analysis("```json\n" + self.answer() + "\n```", {"7.А"}, set(), self.MESSAGES)
        self.assertFalse(err)

    def test_not_json(self):
        _, err = validate.analysis("Конечно! Вот ответ.", {"7.А"}, set(), self.MESSAGES)
        self.assertTrue(err)

    def test_quote_with_spaces_and_yo(self):
        found = validate.find_quote("директор толкнул", {"m1": "Директор   толкнул. Всё ещё"})
        self.assertEqual(found[0], "m1")
        self.assertTrue(validate.find_quote("все еще", {"m1": "Директор   толкнул. Всё ещё"}))

    def test_reconcile_unknown_question_rejected(self):
        content = json.dumps({"answers": [{"pid": "t1", "qid": "X", "state": "answered", "value": "1", "message": "m1",
                                           "quote": "директор"}], "shared": [], "translations": {}})
        _, err = validate.reconcile(content, {"t1": {"EVENT_DATE"}}, self.MESSAGES)
        self.assertTrue(err)


class Util(unittest.TestCase):
    def test_phone(self):
        for raw in ("+7 900 123-45-67", "89001234567", "8 (900) 123 45 67", "9001234567"):
            self.assertEqual(util.normalize_phone(raw), "+7 900 123-45-67", raw)
        for raw in ("123", "+1 202 555 0100", "телефон", "+7 900 123-45-67-89"):
            self.assertIsNone(util.normalize_phone(raw), raw)

    def test_count_phrase(self):
        self.assertEqual(util.count_phrase(3, {"complaint"}), "о трёх проблемах")
        self.assertEqual(util.count_phrase(1, {"complaint"}), "об одной проблеме")

    def test_greeting_and_anonymity(self):
        self.assertTrue(util.is_greeting_only("Добрый день!"))
        self.assertFalse(util.is_greeting_only("Добрый день, директор нахамил"))
        self.assertTrue(util.wants_anonymity("Можно анонимно?"))

    def test_appeal_number(self):
        self.assertEqual(util.appeal_number(219345), "ОБР-219345")

    def test_working_time(self):
        msk = ZoneInfo("Europe/Moscow")
        settings._cache.update(work_schedule="Пн–Пт 09:00–18:00", non_working_dates=["01.01.2027"])
        try:
            self.assertTrue(settings.is_working_time(datetime(2026, 12, 22, 10, 0, tzinfo=msk)))
            self.assertFalse(settings.is_working_time(datetime(2026, 12, 22, 18, 0, tzinfo=msk)))
            self.assertFalse(settings.is_working_time(datetime(2026, 12, 26, 12, 0, tzinfo=msk)))
            self.assertFalse(settings.is_working_time(datetime(2027, 1, 1, 12, 0, tzinfo=msk)))
        finally:
            settings._cache.update(settings.DEFAULTS)


@unittest.skipUnless(V3.exists(), "нет папки V3")
class MatchesDocs(unittest.TestCase):
    def test_settings_match_docs(self):
        text = (V3 / "05_Настройки.md").read_text(encoding="utf-8")
        section = text.split("## 2. Настройки в БД", 1)[1].split("## 3.", 1)[0]
        documented = re.findall(r"^\| ([a-z_]+) \|", section, re.M)
        self.assertEqual(sorted(documented), sorted(settings.DEFAULTS))

    def test_texts_copy_matches_docs(self):
        bundled = ROOT / "ombudsman" / "data" / "17_Тексты.md"
        self.assertEqual(bundled.read_text(encoding="utf-8"), (V3 / "17_Тексты.md").read_text(encoding="utf-8"))

    def test_env_example_is_copy(self):
        self.assertEqual((ROOT / ".env.example").read_text(encoding="utf-8"), (V3 / ".env.example").read_text(encoding="utf-8"))

    def test_env_keys_documented(self):
        text = (V3 / "05_Настройки.md").read_text(encoding="utf-8").split("## 2.", 1)[0]
        documented = {k.strip() for cell in re.findall(r"^\| ([a-z_0-9, ]+) \|", text, re.M) for k in cell.split(",")}
        used = set(re.findall(r'_(?:str|int|float|bool)\("([a-z_0-9]+)"', (ROOT / "ombudsman" / "config.py").read_text(encoding="utf-8")))
        self.assertFalse(used - documented, used - documented)
