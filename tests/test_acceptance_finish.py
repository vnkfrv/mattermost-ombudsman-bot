"""Приёмка этапа 1 (V3/08): карточки, файлы, анкета, регистрация, правка сообщений, сроки, возврат."""

import asyncio
import json
from datetime import timedelta
from unittest import mock

from ombudsman import settings, texts
from ombudsman.interview import engine as engine_mod
from ombudsman.interview import register, store
from ombudsman.interview.engine import Interview
from ombudsman.main_user import Bot
from tests.acceptance import PHONE, Case, q, topic
from tests.harness import Dialog

T = texts.t
SHORT = "Директор нахамил мне при всех."
TWO = "Директор нахамил мне. Зарплату задержали."
DATE, STATE, WITNESS = q("7.А", "EVENT_DATE"), q("7.А", "CURRENT_STATE"), q("7.А", "WITNESSES")
EVIDENCE = q("7.А", "EVIDENCE")
CARD = "Всё указано верно?"


class CardCase(Case):
    async def two(self, answers: dict | None = None, shared: tuple = ()):
        """Две проблемы — 7.А и 5.Ж — до первой карточки."""
        self.understand(topic("7.А", "нахамил"), topic("5.Ж", "Зарплату задержали"))
        self.know(shared=shared)
        await self.describe(TWO)
        await self.d.press("Всё верно")
        await self.to_card(answers)

    async def change(self, needle: str, value: str, d: Dialog | None = None) -> list[str]:
        """Исправить пункт карточки, в строке которого есть needle."""
        d = d or self.d
        listing = (await d.press("Исправить"))[-1]
        number = next(line.split(".", 1)[0] for line in listing.splitlines() if needle in line and line[:1].isdigit())
        await d.send(number)
        return await (d.press(value) if value in d.labels() else d.send(value))

    async def statuses(self) -> dict:
        return {p["code"]: p["status"] for p in await self.problems()}


class Cards(CardCase):
    async def test_t23_first_card_confirmed_nothing_sent(self):
        self.understand(topic("7.А", "нахамил"), topic("5.Ж", "Зарплату задержали"), topic("8.Б", "вынес коробки"))
        await self.describe("Директор нахамил мне. Зарплату задержали. Грузчик вынес коробки.")
        await self.d.press("Всё верно")
        await self.to_card()
        await self.d.press("Подтвердить")
        self.assertEqual(await self.statuses(), {"7.А": "confirmed", "5.Ж": "draft", "8.Б": "draft"})
        self.assertEqual((await self.packages(), await self.fetchval("SELECT count(*) FROM outbox")), ([], 0))
        self.assertIsNone(await self.fetchval("SELECT public_sequence FROM appeals"))

    async def test_t24_local_and_shared_change(self):
        await self.two({DATE: "8 декабря"}, shared=(("Дата события", ["t1", "t2"], ""),))
        await self.d.press("Подтвердить")
        self.assertIn("Проблема 2.", self.now())
        out = await self.change(q("5.Ж", "CURRENT_STATE"), "Деньги так и не пришли")
        self.assertIn(T("CARD_CHANGED"), out[-1])
        self.assertEqual(await self.statuses(), {"7.А": "confirmed", "5.Ж": "draft"})  # локальная правка чужую карточку не трогает
        await self.change(q("5.Ж", "EVENT_DATE"), "9 декабря")
        self.assertEqual(await self.statuses(), {"7.А": "draft", "5.Ж": "draft"})  # дата общая: проверить обе
        for code in ("7.А", "5.Ж"):
            self.assertEqual((await self.answers(code))["EVENT_DATE"], ("answered", "9 декабря"))
        history = await self.fetch("SELECT v.value FROM answer_versions v JOIN question_instances i ON i.id = v.instance_id JOIN problems p "
                                   "ON p.id = i.problem_id WHERE i.question_ext_id = 'EVENT_DATE' AND p.position = 1 ORDER BY v.created_at")
        self.assertEqual([r["value"] for r in history], ["8 декабря", "9 декабря"])
        text = self.now()
        await self.d.press("Подтвердить")
        self.assertIn("9 декабря", text)
        self.assertNotIn("8 декабря", text + self.now())

    async def test_t25_wrong_number_and_old_button(self):
        await self.two({DATE: "8 декабря"})
        old = self.d.keyboard()
        before = [await self.answers(c) for c in ("7.А", "5.Ж")]
        await self.d.press("Исправить")
        for wrong in ("99", "0", "-1", "первый"):
            self.assertEqual(await self.d.send(wrong), [T("INVALID_ITEM_NUMBER")])
        self.assertEqual(await self.d.press_stale(old[0], old[1][0]), [T("STALE_ACTION")])
        self.assertEqual([await self.answers(c) for c in ("7.А", "5.Ж")], before)
        self.assertEqual(await self.statuses(), {"7.А": "draft", "5.Ж": "draft"})
        await self.d.send("1")
        out = await self.d.send("9 декабря")
        self.assertIn(CARD, out[-1])  # действующая карточка снова на экране
        self.assertIn("9 декабря", out[-1])

    async def test_t27_all_removed_returned_and_passed(self):
        await self.two()
        for _ in range(2):
            await self.d.press("Убрать проблему")
            await self.d.press("Убрать")
        self.assertEqual((self.now(), self.d.labels()), (T("CANCEL_ONLY"), texts.buttons("CANCEL_ONLY")))
        self.assertEqual(await self.packages(), [])
        await self.d.press("Вернуть проблемы")
        self.assertEqual(await self.statuses(), {"7.А": "draft", "5.Ж": "draft"})
        self.assertIn("Проблема 1.", self.now())
        for _ in range(2):
            await self.d.press("Убрать проблему")
            await self.d.press("Убрать")
        await self.d.press("Передать")
        rows = (await self.packages())[0]["content"]["rows"]
        self.assertEqual([(r["priority"], r["number"].count("/")) for r in rows], [("Отменено", 0), ("Отменено", 0)])
        self.assertEqual(await self.statuses(), {"7.А": "cancelled", "5.Ж": "cancelled"})
        self.assertNotIn(T("PHONE"), self.d.all_text())
        self.assertNotIn("Проверьте ваши данные", self.d.all_text())

    async def test_t82_only_problem_removed(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.d.press("Убрать проблему")
        out = await self.d.press("Убрать")
        self.assertEqual(out, [T("CANCELLED_NOTICE", n=1), T("CANCEL_ONLY")])
        self.assertEqual(await self.fire("draft_timeout"), [T("DRAFT_STOPPED")])
        self.assertEqual((await self.packages(), await self.fetchval("SELECT count(public_sequence) FROM appeals")), ([], 0))

    async def test_a21_07_one_cancelled_other_open(self):
        await self.two()
        await self.d.press("Подтвердить")
        await self.d.press("Убрать проблему")
        await self.d.press("Убрать")
        self.assertEqual(await self.statuses(), {"7.А": "confirmed", "5.Ж": "cancelled"})
        out = await self.finish()
        self.assertIn("ОБР-000001", out[-1])
        self.assertEqual({p["code"]: (p["status"], p["final_order"]) for p in await self.problems()},
                         {"7.А": ("open", 1), "5.Ж": ("cancelled", 2)})
        rows = (await self.packages())[0]["content"]["rows"]
        self.assertTrue(all(r["number"].startswith("ОБР-000001-") for r in rows))

    async def test_a21_04_answer_edited_in_chat_touches_one_card(self):
        self.file("doc", "Расчёт.png")
        self.understand(topic("7.А", "нахамил"), topic("5.Ж", "Зарплату задержали"))
        d = Dialog(self.engine, self.chat, "u2")
        await self.describe(TWO, d)
        await d.press("Всё верно")
        await self.until(DATE, d=d)
        await d.send("8 декабря")
        first_date = d.last_post
        await self.until("Обсуждаем проблему 2", d=d)
        await d.send("9 декабря")
        await self.until(q("5.Ж", "EVIDENCE"), d=d)
        await d.send("", files=["doc"])
        await self.to_card(d=d)
        card1 = self.now(d)
        await d.press("Подтвердить")
        card2 = self.now(d)
        self.assertEqual(("8 декабря" in card1, "9 декабря" in card1, "Расчёт.png" in card1), (True, False, False))
        self.assertEqual(("8 декабря" in card2, "9 декабря" in card2, "Расчёт.png" in card2), (False, True, True))
        await d.press("Подтвердить")
        out = await d.edit(first_date, "7 декабря")
        self.assertIn("Проблема 1.", out[-1])
        self.assertIn("7 декабря", out[-1])
        rows = await self.fetch("SELECT p.status FROM problems p JOIN appeals a ON a.id = p.appeal_id JOIN users u ON u.id = a.user_id "
                                "WHERE u.mm_user_id = 'u2' ORDER BY p.position")
        self.assertEqual([r["status"] for r in rows], ["draft", "confirmed"])

    async def test_a21_06_code_changed_during_intake(self):
        """До регистрации: тот же номер и ID проблемы, один действующий код, прежний — в истории."""
        await self.begin(SHORT, topic("7.А", "нахамил"))
        pid = (await self.problems())[0]["id"]
        self.gateway.patch["summaries"] = lambda d, r: {"problems": [{**r["problems"][0], "code": "5.Ж"}]}
        await self.to_card()
        rows = await self.problems()
        self.assertEqual([(p["id"], p["code"], p["position"]) for p in rows], [(pid, "5.Ж", 1)])
        history = await self.fetch("SELECT c.code FROM classifications x JOIN categories c ON c.id = x.category_id ORDER BY x.revision")
        self.assertEqual([r["code"] for r in history], ["7.А", "5.Ж"])

    async def test_a22_06_witness_name_removed(self):
        self.know(("t1", "EVENT_DATE@e1", "8 декабря"))
        await self.begin("8 декабря он толкнул меня, потом ещё раз", topic("7.А", "толкнул меня", episodes=[
            {"label": "толкнул впервые"}, {"label": "толкнул ещё раз"}]))
        self.gateway.patch["summaries"] = lambda d, r: {"problems": [{**p, "summary": p["summary"] + " Это видела Ольга."}
                                                                     for p in r["problems"]]}
        await self.until(WITNESS, {DATE: "10 декабря"})
        await self.d.send("Да, Ольга")
        card = await self.to_card({WITNESS: "Да, Вера"})
        self.assertIn("Ольга", card)
        self.assertIn("Вера", card)
        self.gateway.patch["edit_card"] = lambda d, r: {**r, "summary": "Вас толкнули дважды."}
        out = await self.change(WITNESS, "Нет")
        self.assertNotIn("Ольга", out[-1])
        self.assertIn(f"{WITNESS} (толкнул впервые) — Нет", out[-1])
        self.assertIn(f"{WITNESS} (толкнул ещё раз) — Да, Вера", out[-1])
        changed = self.gateway.sent("edit_card")["problem"]["changed"]
        self.assertEqual((changed["old"], changed["new"]), ("Да, Ольга", "Нет"))
        got = await self.answers("7.А")
        self.assertEqual((got["EVENT_DATE@e1"][1], got["EVENT_DATE@e2"][1]), ("8 декабря", "10 декабря"))
        self.assertEqual((got["WITNESSES@e1"][1], got["WITNESSES@e2"][1]), ("Нет", "Да, Вера"))
        values = [r["value"] for r in await self.fetch(
            "SELECT v.value FROM answer_versions v JOIN question_instances i ON i.id = v.instance_id WHERE i.question_ext_id = 'WITNESSES' "
            "AND i.scope_key = 'e1' ORDER BY v.created_at")]
        self.assertEqual(values, ["Да, Ольга", "Нет"])
        await self.finish()
        self.assertNotIn("Ольга", json.dumps((await self.packages())[0]["content"]["rows"], ensure_ascii=False))

    async def test_a22_06_stale_name_rejected_from_model(self):
        """Модель дважды вернула прежнее имя: суть собирается без ИИ и без него."""
        await self.begin(SHORT, topic("7.А", "нахамил"))
        self.gateway.patch["summaries"] = lambda d, r: {"problems": [{**p, "summary": "Вам нахамили. Да, Ольга видела."} for p in r["problems"]]}
        await self.to_card({WITNESS: "Да, Ольга"})
        self.gateway.patch["edit_card"] = lambda d, r: {**r, "summary": "Вам нахамили. Да, Ольга видела."}
        out = await self.change(WITNESS, "Нет")
        self.assertNotIn("Ольга", out[-1])
        self.assertEqual(self.gateway.stages().count("edit_card"), 2)
        self.assertIn("сводка без ИИ", (await self.problems())[0]["manual_reason"])

    async def test_card_addition_declined_and_accepted(self):
        self.file("f1", "Фото.png")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.d.send("Забудьте про это", files=["f1"])
        out = await self.d.press("Не нужно")
        self.assertNotIn("Фото.png", out[-1])
        self.assertNotIn("Забудьте", out[-1])
        await self.d.send("Он кричал", files=["f1"])
        out = await self.d.press("Добавить")
        self.assertIn("Фото.png", out[-1])
        self.assertIn("Он кричал", out[-1])


class Files(CardCase):
    async def test_t61_scopes_chosen_by_person(self):
        for fid in ("one", "all", "none"):
            self.file(fid)
        self.understand(topic("7.А", "нахамил"), topic("5.Ж", "Зарплату задержали"))
        await self.d.send(TWO, files=["one", "all", "none"])
        await self.d.press(T("DESCRIPTION_DONE"))
        await self.d.press("Всё верно")
        await self.until("К какой проблеме")
        self.assertEqual(self.d.labels(), ["Проблема 1. Тема 7.А", "Проблема 2. Тема 5.Ж", "Ко всем", "Не передавать"])
        self.assertIn("one.png", self.now())
        await self.d.press("Проблема 2. Тема 5.Ж")
        await self.d.press("Ко всем")
        await self.d.press("Не передавать")
        self.assertIn("Файлы: «all.png»", self.now())
        await self.d.press("Подтвердить")
        self.assertIn("Файлы: «one.png», «all.png»", self.now())
        await self.finish()
        pkg = (await self.packages())[0]
        self.assertEqual([r["files"] for r in pkg["content"]["rows"]], [["all.png"], ["one.png", "all.png"]])
        self.assertNotIn("none.png", json.dumps(pkg["content"]["rows"]))

    async def test_t61_file_during_question_belongs_to_problem(self):
        self.file("during")
        self.understand(topic("7.А", "нахамил"), topic("5.Ж", "Зарплату задержали"))
        d = Dialog(self.engine, self.chat, "u2")
        await self.describe(TWO, d)
        await d.press("Всё верно")
        await self.until("Обсуждаем проблему 2", d=d)
        await d.send("Вот документ", files=["during"])
        await self.to_card(d=d)
        self.assertNotIn("К какой проблеме", d.all_text())
        self.assertNotIn("during.png", self.now(d))
        await d.press("Подтвердить")
        self.assertIn("during.png", self.now(d))

    async def test_t62_limits_and_dangerous(self):
        mb = 1024 * 1024
        blocked = {
            "virus.exe": ("FILE_REASON_TYPE", {}), "big.png": ("FILE_REASON_SIZE", {"limit": 20}), "script.txt": ("FILE_REASON_TYPE", {}),
            "hidden.png": ("FILE_REASON_TYPE", {}), "unread.png": ("FILE_REASON_CHECK", {})}
        self.file("virus.exe", "virus.exe")
        self.file("big.png", "big.png", size=20 * mb + 1)
        self.file("script.txt", "script.txt", mime="text/javascript")
        self.file("hidden.png", "hidden.png")
        self.file("unread.png", "unread.png")
        self.chat.heads.update({"hidden.png": b"MZ\x90\x00", "unread.png": None})
        await self.d.send(SHORT)
        for name, (reason, kw) in blocked.items():
            out = await self.d.send("Смотрите", files=[name])
            self.assertIn(T("FILE_BLOCKED", filename=name, reason=T(reason, **kw)), out, name)
        out = await self.d.send("Смотрите", files=["нет такого"])
        self.assertIn(T("FILE_BLOCKED", filename="файл", reason=T("FILE_REASON_CHECK")), out)
        self.assertEqual(await self.fetchval("SELECT count(*) FROM files"), 0)  # непринятое не хранится и не уйдёт
        with mock.patch.object(engine_mod, "FILES_PER_APPEAL", 2):
            for fid in ("a", "b", "a", "c"):
                self.file(fid)
                out = await self.d.send("Смотрите", files=[fid])
                self.assertEqual(T("FILE_LIMIT", limit=2) in out, fid == "c", fid)  # повтор того же файла второй раз не считается
        with mock.patch.object(engine_mod, "APPEAL_FILES_MAX_MB", 1):
            self.file("d", size=mb)
            out = await self.d.send("Смотрите", files=["d"])
            self.assertIn(T("FILE_BLOCKED", filename="d.png", reason=T("FILE_REASON_TOTAL", limit=1)), out)
        self.assertEqual([r["name"] for r in await self.fetch("SELECT name FROM files ORDER BY created_at")], ["a.png", "b.png"])

    async def test_t62_limit_per_problem(self):
        for n in range(4):
            self.file(f"f{n}")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.until(EVIDENCE)
        with mock.patch.object(engine_mod, "FILES_PER_PROBLEM", 3):
            out = await self.d.send("", files=["f0", "f1", "f2", "f3"])
        self.assertIn(T("FILE_LIMIT", limit=3), out)
        card = await self.to_card()
        self.assertIn("Файлы: «f0.png», «f1.png», «f2.png»", card)

    async def test_a3_26_files_edited_in_card(self):
        for fid in ("old1", "old2", "new"):
            self.file(fid)
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.until(EVIDENCE)
        await self.d.send("", files=["old1", "old2"])
        await self.to_card()
        listing = (await self.d.press("Исправить"))[-1]
        number = next(line.split(".")[0] for line in listing.splitlines() if "Состав файлов" in line)
        out = await self.d.send(number)
        self.assertIn("1. old1.png\n2. old2.png", out[-1])
        self.assertIn(T("INVALID_ITEM_NUMBER"), await self.d.send("3"))
        out = await self.d.send("1")
        self.assertIn("1. old2.png", out[-1])
        self.assertNotIn("old1.png", out[-1])
        out = await self.d.send("", files=["new"])
        self.assertIn("1. old2.png\n2. new.png", out[-1])
        out = await self.d.press(self.d.labels()[0])
        self.assertIn(T("CARD_CHANGED"), out[-1])
        self.assertIn("Файлы: «old2.png», «new.png»", out[-1])
        history = await self.fetch("SELECT f.name, s.removed_at IS NOT NULL AS removed FROM file_scopes s JOIN files f ON f.id = s.file_id "
                                   "ORDER BY f.created_at")
        self.assertEqual([(r["name"], r["removed"]) for r in history], [("old1.png", True), ("old2.png", False), ("new.png", False)])
        await self.finish()
        self.assertEqual((await self.packages())[0]["content"]["rows"][0]["files"], ["old2.png", "new.png"])


class Profile(CardCase):
    async def to_profile(self, d: Dialog | None = None):
        d = d or self.d
        self.understand(topic("7.А", "нахамил"))
        await self.describe(SHORT, d)
        await d.press("Всё верно")
        await self.to_card(d=d)
        return await d.press("Подтвердить")

    async def test_t12_a3_23_known_values(self):
        await self.to_profile()
        await self.finish()
        await self.d.send(SHORT)
        await self.d.press("Создать новое")
        await self.d.press(T("DESCRIPTION_DONE"))
        await self.d.press("Всё верно")
        await self.to_card()
        out = await self.d.press("Подтвердить")
        self.assertEqual((out, self.d.labels()), ([T("PHONE_PREVIOUS", phone=PHONE)], ["Да", "Другой номер"]))
        await self.d.press("Да")
        await self.fill_profile()
        text = self.now()
        self.assertIn(f"1. ФИО — Соколов Андрей · {T('FROM_PROFILE')}", text)
        self.assertIn(f"2. Должность — продавец-кассир · {T('FROM_PROFILE')}", text)
        self.assertIn(f"5. Телефон — {PHONE}\n", text + "\n")
        await self.d.press("Исправить")
        self.assertEqual(await self.d.send("2"), [T("PROFILE_INACCURACY")])
        out = await self.d.send("Я уже администратор")
        self.assertIn("2. Должность — продавец-кассир", out[-1])  # значение из Tag не меняется
        await self.d.press("Исправить")
        self.assertEqual(await self.d.send("5"), [T("PHONE")])
        out = await self.d.send("8 911 000-00-00")
        self.assertIn("5. Телефон — +7 911 000-00-00", out[-1])
        await self.d.press("Данные верны")
        applicant = (await self.packages())[-1]["content"]["applicant"]
        self.assertEqual((applicant["job_title"], applicant["phone"], applicant["inaccuracy_comment"]),
                         ("продавец-кассир", "+7 911 000-00-00", "Должность: Я уже администратор"))

    async def test_t12_other_number(self):
        await self.to_profile()
        await self.finish()
        await self.d.send("Привет")
        await self.d.press("Создать новое")
        await self.to_profile()
        self.assertEqual(await self.d.press("Другой номер"), [T("PHONE")])
        await self.d.send("8 911 000-00-00")
        await self.fill_profile()
        self.assertIn("+7 911 000-00-00", self.now())

    async def test_t74_only_missing_fields(self):
        people = {"full": {"username": "full", "first_name": "Анна", "last_name": "Ким", "position": "кассир"},
                  "nojob": {"username": "nojob", "first_name": "Анна", "last_name": "Ким"},
                  "noname": {"username": "noname", "position": "кассир"}}
        self.chat.profiles.update(people)
        for user in people:
            d = Dialog(self.engine, self.chat, user)
            self.assertEqual(await self.to_profile(d), [T("PHONE")])
            for refusal in ("не хочу давать", "не знаю"):
                self.assertEqual(await d.send(refusal), [T("PHONE_REQUIRED")])
            self.assertEqual(await d.send("12345"), [T("INVALID_PHONE")])
            self.assertEqual(await self.fetchval("SELECT count(*) FROM appeals a JOIN users u ON u.id = a.user_id WHERE u.mm_user_id = $1 "
                                                 "AND public_sequence IS NOT NULL", user), 0)
            out = await d.send(PHONE)
            if user == "nojob":
                self.assertEqual(out, [T("POSITION")])
                out = await d.press("Не работаю в компании")
            self.assertEqual(out, [T("WORKPLACE")])
            self.assertIn("Не работаю в компании", d.labels())
            out = await d.press("Не работаю в компании")
            self.assertEqual(out, [T("UNIT_FORMAT")])
            self.assertEqual(d.labels()[-1], "Не работаю в компании")
            out = await d.press("Не работаю в компании")
            self.assertIn("1. ФИО — " + ("noname" if user == "noname" else "Ким Анна"), out[-1])
            await d.press("Данные верны")
        rows = await self.fetch("SELECT job_title, workplace, unit_format, phone FROM applicant_profiles ORDER BY full_name, job_title")
        self.assertEqual({r["phone"] for r in rows}, {PHONE})
        self.assertEqual(sorted(r["job_title"] for r in rows), ["Не работаю в компании", "кассир", "кассир"])

    async def test_t74_other_unit_format(self):
        await self.to_profile()
        await self.d.send(PHONE)
        await self.d.send("Казань")
        self.assertEqual(await self.d.press("Другое"), [T("UNIT_FORMAT_OTHER")])
        out = await self.d.send("Тёмный склад")
        self.assertIn("4. Формат подразделения — Тёмный склад", out[-1])

    async def test_t75_lists_start_from_one(self):
        await self.two({DATE: "8 декабря"})
        for n in (1, 2):
            listing = (await self.d.press("Исправить"))[-1]
            self.assertIn("\n1. " + DATE, listing)
            await self.d.send("1")
            out = await self.d.send(f"{n} декабря")
            self.assertIn(f"Проблема {n}.", out[-1])
            await self.d.press("Подтвердить")
        self.assertEqual([(await self.answers(c))["EVENT_DATE"][1] for c in ("7.А", "5.Ж")], ["1 декабря", "2 декабря"])
        await self.fill_profile()
        listing = (await self.d.press("Исправить"))[-1]
        self.assertIn("\n1. ФИО\n2. Должность", listing)
        await self.d.send("3")
        out = await self.d.send("Москва")
        self.assertIn("3. Место работы — Москва", out[-1])
        self.assertEqual([(await self.answers(c))["EVENT_DATE"][1] for c in ("7.А", "5.Ж")], ["1 декабря", "2 декабря"])


class Registration(CardCase):
    async def test_t81_profile_then_single_registered(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        self.assertIn(T("LAST_SUMMARY_HINT"), self.now())
        await self.confirm_cards()
        await self.fill_profile()
        self.assertEqual((self.d.labels(), await self.packages()), (["Данные верны", "Исправить"], []))
        out = await self.d.press("Данные верны")
        self.assertEqual(out, [T("REGISTERED", appeal_number="ОБР-000001")])
        for hidden in ("Кадры", "хаб", "7.А", "Высокий"):
            self.assertNotIn(hidden, out[0])

    async def test_t83_attachment_or_route_changed_after_check(self):
        await self.both_modes("HR", "ACCOUNTING")
        self.file("late", "Поздний.png")
        self.understand(topic("7.А", "нахамил"))
        await self.describe(SHORT)
        await self.d.press("Всё верно")
        await self.to_card()
        await self.confirm_cards()
        await self.fill_profile()
        old = self.d.keyboard()
        await self.d.send("", files=["late"])
        self.assertEqual(await self.d.press_stale(old[0], old[1][0]), [T("STALE_ACTION")])
        self.assertEqual(await self.packages(), [])
        await self.d.press("Данные верны")
        self.assertIn("Поздний.png", self.now())  # сначала — к какой проблеме отнести файл
        out = await self.d.press(self.d.labels()[0])
        self.assertIn("Файлы: «Поздний.png»", out[-1])
        self.gateway.patch["edit_card"] = lambda d, r: {**r, "code": "5.Ж"}
        await self.confirm_cards()
        old = self.d.keyboard()
        first = await self.fetchval("SELECT mm_post_id FROM messages WHERE purpose = 'description' AND direction = 'in'")
        await self.d.edit(first, "Зарплату задержали на неделю.")
        self.assertEqual(await self.d.press_stale(old[0], old[1][0]), [T("STALE_ACTION")])
        await self.to_card()
        await self.finish()
        self.assertEqual([p["recipient_key"] for p in await self.packages("INITIAL")], ["ACCOUNTING", "hub"])  # маршрут — по новому коду
        for name in ("Кадры", "Бухгалтерия", "HR", "хаб"):
            self.assertNotIn(name, self.d.all_text())

    async def test_t84_failure_before_registration(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.confirm_cards()
        await self.fill_profile()
        bot = Bot.__new__(Bot)
        bot.chat, bot.engine = self.chat, self.engine
        pid, keys = self.d.keyboard()
        with mock.patch.object(register, "build_packages", side_effect=RuntimeError("БД недоступна")):
            with self.assertRaises(RuntimeError) as e:
                await self.d.press("Данные верны")
            await bot._failed("dm-u1", "кнопки", e.exception)
        out = self.d.new()
        self.assertEqual(out[-1], T("TECH_ERROR"))
        self.assertNotIn("БД", out[-1])
        self.assertEqual((await self.fetchval("SELECT public_sequence FROM appeals"), await self.packages()), (None, []))
        self.assertEqual((await self.state(), self.d.keyboard()[0]), ("PROFILE_CHECK", pid))  # черновик и его кнопки на месте
        out = await self.d.press("Данные верны")
        self.assertIn("ОБР-", out[-1])
        self.assertEqual(len(await self.packages()), 1)

    async def test_t84_failure_after_registration(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.confirm_cards()
        await self.fill_profile()
        self.chat.fail_send = True
        with self.assertRaises(RuntimeError):
            await self.d.press("Данные верны")
        self.chat.fail_send = False
        self.assertEqual(len(await self.packages()), 1)
        out = await self.d.press("Данные верны")
        self.assertEqual(out[-1], T("REGISTERED", appeal_number="ОБР-000001"))
        self.assertEqual((len(await self.packages()), await self.fetchval("SELECT count(*) FROM outbox")), (1, 1))

    async def test_t30_t94_repeat_keeps_number_and_packages(self):
        await self.both_modes("HR")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        before = await self.fetch("SELECT id, content FROM delivery_packages ORDER BY id")
        problem = (await self.problems())[0]
        session = (await self.fetch("SELECT * FROM sessions"))[0]
        await self.fetch("UPDATE departments SET connected_at = NULL")
        for _ in range(2):
            appeal, packages = await register.register(session, problem["appeal_id"], None)
            self.assertEqual((appeal["public_sequence"], packages), (1, []))
        self.assertEqual(await self.fetch("SELECT id, content FROM delivery_packages ORDER BY id"), before)
        after = (await self.problems())[0]
        self.assertEqual((after["id"], after["final_order"]), (problem["id"], problem["final_order"]))
        keys = [r["idempotency_key"] for r in await self.fetch("SELECT idempotency_key FROM outbox")]
        self.assertEqual(len(set(keys)), 2)
        with self.assertRaises(Exception):  # повтор той же доставки отклоняет сама БД
            await self.fetch("INSERT INTO outbox(package_id, idempotency_key) VALUES ($1, $2)", before[0]["id"], keys[0])


class Restart(CardCase):
    async def test_t66_restart_in_the_middle(self):
        await self.two({DATE: "8 декабря"})
        await self.d.press("Подтвердить")
        self.d.engine = self.engine = Interview(self.chat, self.gateway)
        await self.engine.recover()
        self.assertEqual(self.d.new(), [])  # лишних сообщений нет
        self.assertEqual(await self.statuses(), {"7.А": "confirmed", "5.Ж": "draft"})
        await self.finish()
        self.assertEqual(len(await self.packages()), 1)

    async def test_t66_interrupted_event_and_missed_messages(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        kbd = self.d.keyboard()
        real = self.engine._read_answer

        async def killed(*args):
            raise asyncio.CancelledError  # бота остановили посреди обработки
        self.engine._read_answer = killed
        with self.assertRaises(asyncio.CancelledError):
            await self.d.send("8 декабря")
        self.engine._read_answer = real
        self.assertIsNotNone(await self.fetchval("SELECT busy_since FROM sessions"))
        now_ms = int(store.now().timestamp() * 1000)
        self.chat.missed = [{"id": "missed-1", "user_id": "u1", "channel_id": "dm-u1", "message": "Казань", "create_at": now_ms}]
        self.d.engine = self.engine = Interview(self.chat, self.gateway)
        for _ in range(2):  # повтор восстановления ничего не удваивает
            await self.engine.recover()
        got = await self.answers("7.А")
        self.assertEqual((got["EVENT_DATE"], got["EVENT_PLACE"]), (("answered", "8 декабря"), ("answered", "Казань")))
        self.assertIn(STATE, self.now())
        self.assertEqual((self.chat.posts[kbd[0]]["keys"], self.d.keyboards_visible()), ([], 1))
        self.assertIsNone(await self.fetchval("SELECT busy_since FROM sessions"))

    async def test_t66_timer_survives_restart_and_failure(self):
        self.understand(topic("7.А", "бьют", danger="current"), danger="current")
        await self.describe("Меня сейчас бьют")
        await self.fetch("UPDATE timers SET due_at = now() - interval '1 second' WHERE kind = 'emergency_phone'")
        self.d.engine = self.engine = Interview(self.chat, self.gateway)
        timer = next(t for t in await store.due_timers() if t["kind"] == "emergency_phone")
        with mock.patch.object(register, "build_packages", side_effect=RuntimeError("сбой")):
            with self.assertRaises(RuntimeError):
                await self.engine.on_timer(timer)
        self.assertEqual(await self.fetchval("SELECT state FROM timers WHERE id = $1", timer["id"]), "pending")
        await self.fire("emergency_phone")
        await self.fire("emergency_phone")
        self.assertEqual(len(await self.packages("EMERGENCY")), 1)

    async def test_t68_duplicates_and_simultaneous(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        for _ in range(2):
            await self.engine.on_message("u1", "dm-u1", "same", "8 декабря", [])
        self.assertEqual((await self.answers("7.А"))["EVENT_PLACE"][0], "missing")  # повтор не стал ответом на следующий вопрос
        await asyncio.gather(*(self.engine.on_message("u1", "dm-u1", f"par-{n}", text, []) for n, text in enumerate(("Казань", "Идёт проверка"))))
        got = await self.answers("7.А")
        self.assertEqual([got[k][1] for k in ("EVENT_DATE", "EVENT_PLACE", "CURRENT_STATE")], ["8 декабря", "Казань", "Идёт проверка"])
        self.assertEqual(self.d.keyboards_visible(), 1)
        pid, keys = self.d.keyboard()
        ctx = {k: v for k, v in keys[0].items() if k != "label"}
        await asyncio.gather(*(self.engine.on_button("u1", "dm-u1", pid, dict(ctx)) for _ in range(3)))
        got = await self.answers("7.А")
        self.assertEqual([got[k][0] for k in ("REGULARITY", "PERSON_NAME")], ["unknown", "missing"])
        versions = await self.fetchval("SELECT max(n) FROM (SELECT count(*) AS n FROM answer_versions GROUP BY instance_id) x")
        self.assertEqual(versions, 1)


class PostChanges(CardCase):
    async def test_t67_description_edited_before_analysis(self):
        await settings.set_value("description_word_threshold", 7)
        await self.d.send(SHORT)
        out = await self.d.edit(self.d.last_post, "Директор нахамил мне при всех вчера утром на кассе.")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])
        self.assertEqual(self.d.keyboards_visible(), 1)
        await self.d.press(T("DESCRIPTION_DONE"))
        self.assertEqual([m["text"] for m in self.gateway.sent("analysis")["messages"]], ["Директор нахамил мне при всех вчера утром на кассе."])
        rows = await self.fetch("SELECT text, event, superseded_at IS NULL AS live FROM messages WHERE mm_post_id = $1 ORDER BY observed_at, live",
                                self.d.last_post)
        self.assertEqual([(r["text"], r["live"]) for r in rows], [(SHORT, False), ("Директор нахамил мне при всех вчера утром на кассе.", True)])

    async def test_t67_edited_answer_and_deleted_fact(self):
        await self.begin("Директор нахамил мне 8 декабря.", topic("7.А", "нахамил"))
        await self.until(q("7.А", "EVENT_PLACE"), {DATE: "8 декабря"})
        await self.d.send("Казань")
        place = self.d.last_post
        await self.d.edit(place, "Москва")
        self.assertEqual((await self.answers("7.А"))["EVENT_PLACE"], ("answered", "Москва"))
        await self.d.delete(place)
        self.assertEqual((await self.answers("7.А"))["EVENT_PLACE"][0], "missing")
        await self.until(q("7.А", "EVENT_PLACE"))  # вопрос задан заново
        await self.d.send("Самара")
        card = await self.to_card()
        self.assertIn("Самара", card)
        self.assertNotIn("Москва", card)
        versions = [r["value"] for r in await self.fetch(
            "SELECT v.value FROM answer_versions v JOIN question_instances i ON i.id = v.instance_id WHERE i.question_ext_id = 'EVENT_PLACE' "
            "ORDER BY v.created_at")]
        self.assertEqual(versions, ["Казань", "Москва", "", "Самара"])

    async def test_t67_quote_removed_with_text(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        self.assertIn("«", await self.to_card())
        first = await self.fetchval("SELECT mm_post_id FROM messages WHERE purpose = 'description' AND direction = 'in'")
        self.gateway.patch["edit_card"] = lambda d, r: {"summary": "Директор был груб.", "quotes": []}
        await self.d.edit(first, "Директор был груб со мной.")
        card = await self.to_card()  # ответы, взятые из прежнего текста, спрошены заново
        self.assertIn(T("CARD_CHANGED"), card)
        self.assertNotIn("нахамил", card)
        self.assertEqual(await self.fetchval("SELECT count(*) FROM problem_quotes"), 0)

    async def test_t67_after_registration_package_is_immutable(self):
        await self.both_modes("HR")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        before = await self.packages("INITIAL")
        first = await self.fetchval("SELECT mm_post_id FROM messages WHERE purpose = 'description' AND direction = 'in'")
        await self.d.edit(first, "Директор накричал на меня.")
        follow = await self.packages("FOLLOWUP")
        self.assertEqual([p["recipient_key"] for p in follow], ["HR", "hub"])
        self.assertIn("Директор накричал на меня.", follow[0]["content"]["text"])
        await self.d.edit(first, "Директор накричал на меня.")  # повтор события
        await self.d.delete(first)
        self.assertEqual(len(await self.packages("FOLLOWUP")), 2)
        self.assertEqual(await self.packages("INITIAL"), before)
        events = [r["event"] for r in await self.fetch("SELECT event FROM messages WHERE mm_post_id = $1 ORDER BY observed_at", first)]
        self.assertEqual(events[1:], ["edited", "deleted"])

    async def test_t67_unknown_post_leaves_gap(self):
        await self.d.send(SHORT)
        await self.d.edit("never-seen", "Новый текст")
        self.assertEqual(await self.fetchval("SELECT event FROM messages WHERE mm_post_id = 'never-seen'"), "gap")
        await self.d.press(T("DESCRIPTION_DONE"))
        await self.d.press("Всё верно")
        await self.to_card()
        await self.finish()
        transcript = (await self.packages())[0]["content"]["transcript"]
        self.assertIn("Сотрудник (пробел архива: прежний текст не получен): Новый текст", transcript)


class Terms(CardCase):
    async def test_t28_a3_20_silence(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.d.send("8 декабря")
        last = await self.fetchval("SELECT last_activity_at FROM sessions")
        due = {r["kind"]: r["due_at"] - last for r in await self.fetch("SELECT kind, due_at FROM timers WHERE state = 'pending'")}
        self.assertEqual(due, {"draft_warning_1": timedelta(hours=24), "draft_warning_2": timedelta(hours=44), "draft_timeout": timedelta(hours=48)})
        self.assertEqual(await self.fire("draft_warning_1"), [T("DRAFT_WARNING")])
        out = await self.d.send("Здравствуйте")
        self.assertEqual(out[0], T("DRAFT_CONTINUE"))
        self.assertIn(q("7.А", "EVENT_PLACE"), out[1])  # возврат до срока — с последнего вопроса
        self.assertEqual((await self.answers("7.А"))["EVENT_DATE"], ("answered", "8 декабря"))
        self.assertEqual(await self.fetchval("SELECT count(*) FROM timers WHERE state = 'pending'"), 3)  # отсчёт заново
        self.assertEqual(await self.fire("draft_warning_1"), [T("DRAFT_WARNING")])
        self.assertEqual(await self.fire("draft_warning_2"), [T("DRAFT_LAST_WARNING", hours=4)])
        out = await self.fire("draft_timeout")
        self.assertEqual(out, [T("DRAFT_STOPPED")])
        self.assertEqual((await self.state(), await self.packages()), ("ABANDONED", []))
        self.assertEqual(await self.statuses(), {"7.А": "abandoned"})
        self.assertGreater(await self.fetchval("SELECT count(*) FROM messages"), 5)  # архив черновика цел
        self.assertEqual(self.d.keyboards_visible(), 0)

    async def test_t71_open_problem_not_removed_by_timers(self):
        self.file("doc")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.until(EVIDENCE)
        await self.d.send("", files=["doc"])
        await self.to_card()
        await self.finish()
        self.assertEqual(await self.fetchval("SELECT count(*) FROM timers WHERE state = 'pending'"), 0)
        await self.fetch("UPDATE timers SET due_at = now() - interval '400 days'")
        self.assertEqual(await store.due_timers(), [])
        self.assertEqual(await self.statuses(), {"7.А": "open"})
        row = (await self.fetch("SELECT f.mm_file_id, f.appeal_id, s.problem_id FROM files f JOIN file_scopes s ON s.file_id = f.id"))[0]
        self.assertEqual((row["mm_file_id"], row["problem_id"]), ("doc", (await self.problems())[0]["id"]))
        self.assertIsNotNone(row["appeal_id"])

    async def test_t71_quiet_session_closes_silently(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        await self.d.send("Привет")
        kinds = {r["kind"] for r in await self.fetch("SELECT kind FROM timers WHERE state = 'pending'")}
        self.assertEqual(kinds, {"draft_timeout"})
        self.assertEqual(await self.fire("draft_timeout"), [])
        self.assertEqual(await self.statuses(), {"7.А": "open"})


class Return(CardCase):
    async def menu(self, d: Dialog | None = None) -> list[str]:
        d = d or self.d
        await d.send("Здравствуйте")
        await d.press("По существующему обращению")
        return await d.press(d.labels()[0])

    async def test_t42_a3_18_status_request(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        await self.menu()
        self.assertEqual(await self.d.press("Запросить статус"), [T("STATUS_REQUESTED")])
        self.assertEqual([(p["recipient_key"], p["kind"]) for p in (await self.packages())[1:]], [("hub", "STATUS_REQUEST")])
        await self.fetch("UPDATE status_requests SET requested_at = requested_at - interval '1 hour'")
        await self.menu()
        out = await self.d.press("Запросить статус")
        self.assertIn("уже передан", out[-1])
        self.assertEqual(len(await self.packages()), 2)
        await self.fetch("UPDATE status_requests SET requested_at = requested_at - interval '24 hours'")
        await self.menu()
        self.assertEqual(await self.d.press("Запросить статус"), [T("STATUS_REQUESTED")])
        self.assertEqual(len(await self.packages()), 3)
        text = self.d.all_text()
        for hidden in ("open", "Открыт", "Кадры", "хаб"):
            self.assertNotIn(hidden, text)

    async def test_a3_18_status_request_with_departments(self):
        await self.both_modes("HR")
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        await self.menu()
        await self.d.press("Запросить статус")
        pkgs = {p["recipient_key"]: p for p in (await self.packages()) if p["kind"].startswith("STATUS")}
        self.assertEqual({k: p["kind"] for k, p in pkgs.items()}, {"HR": "STATUS_REQUEST", "hub": "STATUS_REQUEST_HUB"})
        name = await self.fetchval("SELECT name FROM departments WHERE key = 'HR'")
        self.assertIn(f"Запрос передан: {name}.", pkgs["hub"]["content"]["text"])

    async def test_a3_24_old_appeal_with_open_problem(self):
        await self.two()
        await self.finish()
        await self.fetch("UPDATE appeals SET registered_at = now() - interval '30 days'")
        await self.fetch("UPDATE problems SET status = 'closed' WHERE position = 1")
        await self.menu()
        self.assertEqual(self.d.labels(), texts.buttons("RECENT_ACTION"))
        out = await self.d.press("Дополнить информацию")  # незакрытая одна — выбирать не из чего
        self.assertIn("Проблема 2. Тема 5.Ж", out[-1])
        await self.d.press("Завершить дополнение")
        await self.fetch("UPDATE problems SET status = 'closed'")
        self.assertIn(T("GREETING"), (await self.d.send("Здравствуйте"))[-1])
        await self.fetch("UPDATE sessions SET closed_at = now() WHERE closed_at IS NULL")
        await self.fetch("UPDATE appeals SET registered_at = now() - interval '6 days'")
        await self.menu()
        self.assertEqual(self.d.labels(), ["Запросить статус"])  # всё закрыто: дополнять и отзывать нечего

    async def test_t97_foreign_appeal_button(self):
        await self.begin(SHORT, topic("7.А", "нахамил"))
        await self.to_card()
        await self.finish()
        await self.d.send("Здравствуйте")
        await self.d.press("По существующему обращению")
        pid, keys = self.d.keyboard()
        other = Dialog(self.engine, self.chat, "u2")
        await other.send("Здравствуйте")
        out = await other.press_stale(pid, keys[0])
        self.assertEqual(out, [])
        self.assertEqual(await self.state(other), "DESCRIPTION")

    async def test_withdrawn_appeal_keeps_history(self):
        await self.two()
        await self.finish()
        await self.menu()
        await self.d.press("Отозвать обращение")
        out = await self.d.press(texts.buttons("WITHDRAW_CONFIRM")[1])
        self.assertEqual(out, [T("WITHDRAW_KEPT")])
        self.assertEqual(await self.statuses(), {"7.А": "open", "5.Ж": "open"})
        await self.menu()
        await self.d.press("Отозвать обращение")
        await self.d.press("Отозвать")
        self.assertEqual(await self.statuses(), {"7.А": "withdrawn", "5.Ж": "withdrawn"})
        self.assertEqual([p["kind"] for p in await self.packages()], ["INITIAL", "WITHDRAWN"])
