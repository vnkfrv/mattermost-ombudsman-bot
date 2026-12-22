"""Приёмка этапа 1 (V3/08): вход, описание, красная кнопка и угроза, виды обращений, лимиты."""

import asyncio
import json
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from ombudsman import db, main_user, settings, texts
from ombudsman.interview import store, util
from ombudsman.main_user import Bot
from tests.acceptance import PHONE, Case, q, topic
from tests.harness import Dialog

T = texts.t
SHORT = "Директор нахамил мне при всех."
RED = T("EMERGENCY_BUTTON")
DONE = T("DESCRIPTION_DONE")


class Description(Case):
    async def test_t01_account_without_job_title(self):
        self.chat.profiles["u1"] = {"username": "u1", "first_name": "Анна", "last_name": "Ким"}
        await self.begin(SHORT)
        await self.to_card()
        await self.d.press("Подтвердить")
        out = await self.d.send(PHONE)
        self.assertEqual(out, [T("POSITION")])  # профиль уточняется, запрета нет
        await self.d.press("Не работаю в компании")
        await self.fill_profile()
        out = await self.d.press("Данные верны")
        self.assertIn("ОБР-000001", out[-1])
        self.assertEqual(await self.fetchval("SELECT job_title FROM applicant_profiles"), "Не работаю в компании")

    async def test_t02_only_direct_messages(self):
        bot = Bot.__new__(Bot)
        bot.chat, bot.engine, bot._timers = self.chat, self.engine, set()

        async def event(channel_type, post_id):
            post = {"id": post_id, "user_id": "u1", "channel_id": "dm-u1", "message": SHORT, "file_ids": []}
            await bot.on_ws_event(json.dumps({"event": "posted", "data": {"channel_type": channel_type, "post": json.dumps(post)}}))
            await asyncio.gather(*main_user._tasks)
        for kind in ("O", "P", "G"):
            await event(kind, "c-" + kind)
        self.assertEqual((self.chat.order, await self.fetchval("SELECT count(*) FROM sessions")), ([], 0))
        await event("D", "dm-1")
        self.assertIn(T("GREETING_WITH_TEXT"), self.last())

    async def test_t04_anonymity(self):
        await self.d.send("Привет")
        out = await self.d.send("Хочу остаться анонимным. " + SHORT)
        self.assertEqual(out[0], T("ANONYMITY_NO_PHONE"))
        await settings.set_value("hotline_phone", "8 800 000-00-00")
        d2 = Dialog(self.engine, self.chat, "u2")
        await d2.send("Привет")
        out = await d2.send("Хочу остаться анонимным. " + SHORT)
        self.assertEqual(out[0], T("ANONYMITY", hotline_phone="8 800 000-00-00"))

    async def test_t05_one_analysis_after_button(self):
        for text in (SHORT, "Это было вчера.", "Рядом стояла кассир Лена."):
            await self.d.send(text)
            self.assertEqual(self.gateway.calls, [])
        await self.d.press(DONE)
        self.assertEqual(self.gateway.stages(), ["analysis"])
        self.assertEqual([m["text"] for m in self.gateway.sent("analysis")["messages"]],
                         [SHORT, "Это было вчера.", "Рядом стояла кассир Лена."])

    async def test_t06_words_summed_pause_is_not_button(self):
        await settings.set_value("description_word_threshold", 8)
        out = await self.d.send(SHORT)
        self.assertIn(T("DESCRIPTION_SHORT"), out[-1])
        self.assertEqual(await self.fire("draft_warning_1"), [T("DRAFT_WARNING")])
        self.assertEqual((self.gateway.calls, await self.state()), ([], "DESCRIPTION_CHECK"))
        out = await self.d.send("Вчера возле кассы.")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])
        self.assertEqual(await self.fetchval("SELECT word_count FROM sessions"), 8)

    async def test_t73_a3_21_red_button_lives_until_description(self):
        await self.d.send("Добрый день!")
        self.assertEqual(self.d.labels(), [RED])
        pid, keys = self.d.keyboard()
        await self.d.send(SHORT)
        self.assertEqual(self.chat.posts[pid], {"channel": "dm-u1", "text": T("GREETING_LOCKED"), "keys": []})
        self.assertEqual((self.d.labels(), self.d.keyboards_visible()), ([DONE], 1))
        d2 = Dialog(self.engine, self.chat, "u2")
        out = await d2.send("Здравствуйте. " + SHORT)
        self.assertEqual((len(out), d2.labels()), (1, [DONE]))  # описание пришло первым: красной кнопки нет, текст не переспрошен

    async def test_t87_late_click_on_red_button(self):
        await self.d.send("Привет")
        pid, keys = self.d.keyboard()
        await self.d.send(SHORT)
        out = await self.d.press_stale(pid, keys[0])
        self.assertEqual(out, [T("STALE_ACTION")])
        self.assertEqual(await self.state(), "DESCRIPTION_CHECK")
        self.assertEqual(self.d.labels(), [DONE])

    async def test_t88_threshold_49_50_51(self):
        for words, key in ((49, "DESCRIPTION_SHORT"), (50, "DESCRIPTION_DETAILED"), (51, "DESCRIPTION_DETAILED")):
            d = Dialog(self.engine, self.chat, f"w{words}")
            out = await d.send(" ".join(["слово"] * words))
            self.assertIn(T(key), out[-1], words)
            self.assertEqual((d.labels(), d.keyboards_visible()), ([DONE], 1))

    async def test_t89_append_same_range_then_threshold(self):
        await settings.set_value("description_word_threshold", 10)
        await self.d.send(SHORT)
        old = self.d.keyboard()
        out = await self.d.send("Вчера утром.")
        self.assertIn(T("DESCRIPTION_APPENDED"), out[-1])
        self.assertEqual(await self.d.press_stale(old[0], old[1][0]), [T("STALE_ACTION")])
        out = await self.d.send("Это видели кассир Лена и охранник.")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])
        await self.d.press(DONE)
        self.assertEqual(self.gateway.stages(), ["analysis"])
        self.assertEqual(len(self.gateway.sent("analysis")["messages"]), 3)

    async def test_t90_no_words(self):
        await self.d.send("Привет")
        self.file("f1", "Фото.png")
        for text, files in (("", []), ("😀👍", []), ("", ["f1"])):
            out = await self.d.send(text, files)
            self.assertEqual(out, [T("DESCRIPTION_EMPTY")])
            self.assertEqual((await self.state(), self.d.labels()), ("DESCRIPTION", [RED]))
        self.assertEqual(await self.fetchval("SELECT name FROM files WHERE scope = 'pending'"), "Фото.png")
        self.assertEqual(util.word_count("Продавец-кассир 12"), 2)
        self.assertEqual(self.gateway.calls, [])

    async def test_t95_invalid_threshold_rejected(self):
        self.assertEqual(settings.word_threshold(), 50)
        for bad in (0, -1, 1.5):
            with self.assertRaises(ValueError):
                await settings.set_value("description_word_threshold", bad)
        await settings.set_value("description_word_threshold", 1)
        out = await self.d.send("Нахамил")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])

    async def test_t64_a3_39_voice_kinds(self):
        voice = "audio/ogg; x-purpose=voice"
        await settings.set_value("description_word_threshold", 5)
        for n, (mime, enabled, spoken) in enumerate((
                (voice, True, SHORT), ("video/mp4; x-purpose=video-note", True, SHORT), (voice, False, SHORT), (voice, True, None),
                ("audio/ogg; x-purpose=voice-e2ee", True, SHORT), ("audio/mpeg", True, SHORT))):
            with self.subTest(mime=mime, enabled=enabled, spoken=spoken):
                await settings.set_value("voice_transcription", enabled)
                d, fid = Dialog(self.engine, self.chat, f"v{n}"), self.file(f"rec{n}", f"rec{n}.ogg", mime=mime)
                self.chat.transcripts = {fid: spoken} if spoken else {}
                await d.send("Привет")
                out = await d.send("", files=[fid])
                row = (await self.fetch("SELECT * FROM messages WHERE voice_file_id = $1", fid))[0]
                self.assertEqual(await self.fetchval("SELECT count(*) FROM files WHERE mm_file_id = $1", fid), 1)
                if n < 2:
                    self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])  # слова расшифровки посчитаны
                    self.assertEqual((row["text"], row["text_source"]), (SHORT, "voice_transcription"))
                else:
                    self.assertEqual((out, row["text"]), ([T("VOICE_NO_TEXT")], ""))
                    self.assertEqual(await self.state(d), "DESCRIPTION")

    async def test_a3_39_transcript_marks_voice(self):
        self.file("v1", "voice.ogg", mime="audio/ogg; x-purpose=voice")
        self.chat.transcripts["v1"] = SHORT
        await self.d.send("", files=["v1"])
        await self.d.press(DONE)
        await self.d.press("Всё верно")
        await self.to_card({"voice.ogg": "Ко всем"})
        await self.finish()
        transcript = (await self.packages())[0]["content"]["transcript"]
        self.assertIn(f"Сотрудник ({T('VOICE_MARK')}): {SHORT}", transcript)


class Emergency(Case):
    async def red(self, text: str) -> list[str]:
        await self.d.send("Привет")
        if RED not in self.d.labels():
            await self.d.press("Создать новое")
        await self.d.press(RED)
        return await self.d.send(text)

    async def test_t85_hint_without_description(self):
        await self.d.send("Привет")
        out = await self.d.press(RED)
        self.assertEqual(out, [T("EMERGENCY_START")])
        self.assertIn("112", out[0])
        self.assertEqual((self.gateway.calls, await self.packages()), ([], []))

    async def test_t86_immediate_analysis(self):
        out = await self.red("Меня сейчас бьют")
        self.assertEqual(self.gateway.stages(), ["analysis"])  # длина не проверяется, «Я всё написал» не нужна
        self.assertEqual(out[-1], T("CRITICAL_PHONE"))

    async def test_t86_a3_06_not_confirmed_goes_ordinary(self):
        out = await self.red("Зарплату задержали на неделю.")
        self.assertEqual(out[0], T("EMERGENCY_NOT_CONFIRMED"))
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))
        await self.d.press("Всё верно")
        self.assertIn("Вопрос 1 из", self.now())
        await self.to_card()
        await self.finish()
        self.assertEqual(self.gateway.stages().count("analysis"), 1)
        row = (await self.problems())[0]
        self.assertEqual((row["current_priority"], row["emergency_registered_at"]), ("P2", None))

    async def test_t31_only_current_danger_is_emergency(self):
        for danger, state in (("none", "PROBLEM_LIST"), ("unclear", "CHECK_DANGER"), ("current", "EMERGENCY_PHONE")):
            d = Dialog(self.engine, self.chat, danger)
            self.understand(topic("7.А", danger=danger), danger=danger)
            await self.describe("Вчера он сказал: «Убью». Сейчас меня никто не трогает.", d)
            self.assertEqual(await self.state(d), state)
            self.assertEqual(T("CRITICAL_112") in d.all_text(), danger == "current")
        self.assertEqual(await self.packages(), [])
        for word in ("вызвал", "выехал", "приедут"):
            self.assertNotIn(word, T("CRITICAL_112") + T("EMERGENCY_START"))
        prompt = self.gateway.requests[0][0]["content"]
        self.assertIn("Отрицание, цитата чужих слов и прошлое событие — не current", prompt)

    async def test_t32_t34_t96_emergency_then_others(self):
        self.understand(topic("5.Ж", "зарплату задержали"), topic("7.А", "Меня бьют", danger="current", title="Нападение"),
                        topic("8.Б", "вынес коробки"), danger="current")
        await self.describe("Меня бьют. Ещё зарплату задержали. И грузчик вынес коробки.")
        self.assertIn(T("CRITICAL_112"), self.d.all_text())
        out = await self.d.send(PHONE)
        self.assertIn("Экстренное обращение ОБР-000001", out[0])
        self.assertIn("«Тема 5.Ж», «Тема 8.Б»", out[-1])
        self.assertEqual([p["code"] for p in await self.problems() if p["final_order"] == 1], ["7.А"])
        await self.d.press("Оформить сейчас")
        self.assertIn("2. Суть темы Тема 5.Ж", self.now().replace("С ваших слов, суть", "Суть"))
        await self.d.press("Всё верно")
        card = await self.to_card()
        self.assertIn("Проблема 2. Тема 5.Ж", card)
        cards = [card]
        while "Подтвердить" in self.d.labels():
            await self.d.press("Подтвердить")
            cards.append(self.last())
        self.assertNotIn("Нападение", "".join(cards))  # зарегистрированную экстренную карточкой не убрать
        await self.fill_profile()
        out = await self.d.press("Данные верны")
        self.assertIn("ОБР-000001", out[-1])
        self.assertEqual({p["code"]: (p["final_order"], p["status"]) for p in await self.problems()},
                         {"7.А": (1, "open"), "5.Ж": (2, "open"), "8.Б": (3, "open")})
        self.assertEqual([p["kind"] for p in await self.packages()], ["EMERGENCY", "INITIAL"])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM appeals"), 1)

    async def test_t33_t91_no_phone_registers_once_late_phone_is_followup(self):
        self.understand(topic("7.А", "Меня сейчас бьют", danger="current"), danger="current")
        out = await self.describe("Меня сейчас бьют")
        self.assertEqual(out[-2:], [T("CRITICAL_112"), T("CRITICAL_PHONE")])
        self.assertEqual(await self.packages(), [])
        for _ in range(2):
            await self.fire("emergency_phone")
        pkg = await self.packages()
        self.assertEqual([(p["recipient_key"], p["kind"]) for p in pkg], [("hub", "EMERGENCY")])
        self.assertIn("телефон не указан", pkg[0]["content"]["rows"][0]["manual_reason"])
        await self.d.send(PHONE)
        follow = await self.packages("FOLLOWUP")
        self.assertIn(PHONE, follow[0]["content"]["text"])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM problems"), 1)

    async def test_t35_a3_10_each_message_goes_to_thread(self):
        await self.both_modes("HR")
        await self.red("Меня сейчас бьют на складе.")
        await self.d.send(PHONE)
        await self.d.send("Он ушёл.")
        await self.d.send("Поправка: это был не склад, а подсобка.")
        rows = [(p["recipient_key"], p["content"]["text"].split(": ", 1)[1]) for p in await self.packages("FOLLOWUP")]
        self.assertEqual(rows, [("HR", "Он ушёл."), ("hub", "Он ушёл."), ("HR", "Поправка: это был не склад, а подсобка."),
                                ("hub", "Поправка: это был не склад, а подсобка.")])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM problems"), 1)
        self.assertEqual(await self.fetchval("SELECT count(*) FROM appeals"), 1)
        self.assertEqual(len(await self.packages("EMERGENCY")), 2)

    async def test_t92_two_clicks_and_timer(self):
        await self.d.send("Меня сейчас бьют на складе.")
        pid, keys = self.d.keyboard()
        ctx = {k: v for k, v in keys[0].items() if k != "label"}
        await asyncio.gather(*(self.engine.on_button("u1", "dm-u1", pid, dict(ctx)) for _ in range(2)))
        self.assertEqual(self.gateway.stages(), ["analysis"])
        await self.fetch("UPDATE timers SET due_at = now() - interval '1 second' WHERE kind = 'emergency_phone'")
        timer = (await store.due_timers())[0]
        await asyncio.gather(self.d.send(PHONE), self.engine.on_timer(timer), self.engine.on_timer(timer))
        self.assertEqual(len(await self.packages("EMERGENCY")), 1)
        self.assertEqual(self.d.all_text().count("Экстренное обращение ОБР-000001"), 1)

    async def test_t92_restart_keeps_threshold_and_text(self):
        await settings.set_value("description_word_threshold", 7)
        await self.d.send(SHORT)
        await settings.set_value("description_word_threshold", 50)
        self.d.engine = self.engine = type(self.engine)(self.chat, self.gateway)
        out = await self.d.send("Вчера утром.")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])  # порог — из сессии, слова прежнего сообщения учтены

    async def test_t93_a3_07_recipients_by_mode(self):
        self.understand(topic("7.А", "на меня напали у склада", danger="current"), danger="current")
        await self.red("на меня напали у склада")
        await self.d.send(PHONE)
        await self.d.press("Завершить дополнение")
        self.assertEqual([p["recipient_key"] for p in await self.packages("EMERGENCY")], ["hub"])
        await self.both_modes("HR")
        out = await self.red("на меня напали у склада")
        self.assertEqual(out[-1], T("EMERGENCY_PHONE_KNOWN", phone=PHONE))  # 112 уже сказано, телефон известен
        self.assertEqual(sum("112" in m for m in out), 0)
        out = await self.d.press("Да")
        self.assertIn("ОБР-000002", out[0])
        pkg = (await self.packages("EMERGENCY"))[1:]
        self.assertEqual([p["recipient_key"] for p in pkg], ["HR", "hub"])
        self.assertEqual([(r["order"], r["priority"]) for r in pkg[1]["content"]["rows"]], [(1, "Критический")])
        self.assertEqual(pkg[1]["content"]["applicant"]["phone"], PHONE)

    async def test_t93_without_code_hub_only(self):
        await self.both_modes("HR", "SB")
        self.understand(topic(None, "Меня бьют", danger="current"), danger="current")
        await self.red("Меня бьют")
        await self.d.send(PHONE)
        self.assertEqual([p["recipient_key"] for p in await self.packages()], ["hub"])

    async def test_a3_08_working_time(self):
        await settings.set_value("work_schedule", "Пн–Пт 09:00–18:00")
        real, msk = settings.is_working_time, ZoneInfo("Europe/Moscow")
        for n, (day, key) in enumerate(((26, "EMERGENCY_REGISTERED_OFFHOURS"), (23, "EMERGENCY_REGISTERED")), 1):
            with mock.patch.object(settings, "is_working_time", lambda d=day: real(datetime(2026, 12, d, 11, 0, tzinfo=msk))):
                await self.red("Меня сейчас бьют на складе.")
                out = await (self.d.press("Да") if n == 2 else self.d.send(PHONE))
            self.assertEqual(out[0], T(key, appeal_number=f"ОБР-00000{n}", work_schedule="Пн–Пт 09:00–18:00"))
            await self.d.press("Завершить дополнение")

    async def test_a3_09_ai_failure_is_emergency(self):
        self.gateway.fail_stages = {"analysis"}
        out = await self.red("Помогите, я на складе")
        self.assertEqual(out[-1], T("CRITICAL_PHONE"))
        await self.d.send(PHONE)
        row = (await self.packages("EMERGENCY"))[0]["content"]["rows"][0]
        self.assertTrue(row["manual_review"])
        self.assertIn("сбой разбора ИИ", row["manual_reason"])

    async def test_a3_22_check_danger_silence(self):
        self.understand(topic("7.А", "Боюсь идти на смену", danger="unclear"), danger="unclear")
        await self.describe("Боюсь идти на смену")
        self.assertEqual(await self.d.send("не знаю"), [T("CHECK_DANGER_REPEAT")])
        self.assertEqual(await self.d.send("правда не знаю"), [])
        kinds = {r["kind"] for r in await self.fetch("SELECT kind FROM timers WHERE state = 'pending'")}
        self.assertEqual(kinds, {"draft_warning_1", "draft_warning_2", "draft_timeout"})
        out = await self.fire("draft_timeout")
        self.assertEqual(out[-1], T("DRAFT_STOPPED"))
        self.assertEqual(await self.packages(), [])

    async def test_a21_05_urgency_of_one_problem(self):
        self.understand(topic("7.А", "Меня бьют", danger="current"), topic("5.Ж", "зарплату задержали"), danger="current")
        await self.describe("Меня бьют. И зарплату задержали.")
        await self.d.send(PHONE)
        await self.d.press("Оформить сейчас")
        await self.d.press("Всё верно")
        await self.to_card()
        await self.finish()
        self.assertEqual({p["code"]: p["current_priority"] for p in await self.problems()}, {"7.А": "P0", "5.Ж": "P2"})
        rows = (await self.packages("INITIAL"))[0]["content"]["rows"]
        self.assertEqual([(r["code"], r["priority"]) for r in rows], [("5.Ж", "Средний")])

    async def test_danger_found_during_review_keeps_other_problem(self):
        """Угроза в свободном дополнении: экстренно уходит новая проблема, начатая оформляется дальше (02 §1)."""
        await self.begin("Зарплату задержали на неделю.", topic("5.Ж", "Зарплату задержали"))
        await self.until(T("FREE_ADDITION"))
        self.review({"danger": "current", "new_topics": [{**topic("7.А"), "quotes": [{"message": "m2", "text": "меня бьют"}]}]})
        out = await self.d.send("Помогите, меня бьют")
        self.assertIn(T("CRITICAL_112"), out)
        out = await self.d.send(PHONE)
        self.assertIn("Экстренное обращение ОБР-000001", out[0])
        self.assertIn("Проблема 2. Тема 5.Ж", await self.to_card())


class Kinds(Case):
    async def test_t03_t41_personal_request_and_witness(self):
        out = await self.describe("Дайте, пожалуйста, телефон коллеги Петрова.")
        self.assertEqual(out[-1], T("PERSONAL_ONLY"))
        self.assertEqual((await self.state(), await self.packages()), ("CLOSED", []))
        self.assertEqual(await self.fetchval("SELECT public_sequence FROM appeals"), None)
        await self.describe("Я видел, как грузчик вынес коробки.")
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))  # свидетель сообщает от своего имени

    async def test_t37_t39_doc_order_only(self):
        out = await self.describe("Нужна справка 2-НДФЛ для банка.")
        self.assertEqual(out, [T("SELF_SERVICE")])
        self.assertEqual((await self.state(), await self.packages()), ("CLOSED", []))
        self.assertEqual(await self.fetchval("SELECT count(*) FROM appeals WHERE public_sequence IS NOT NULL"), 0)

    async def test_t38_doc_order_and_complaint(self):
        out = await self.describe("Нужна справка 2-НДФЛ для банка. Зарплату задержали на неделю.")
        self.assertEqual(out[0], T("SELF_SERVICE"))
        self.assertIn("об одной проблеме", out[1])
        await self.d.press("Всё верно")
        await self.to_card()
        await self.finish()
        rows = (await self.packages())[0]["content"]["rows"]
        self.assertEqual([r["code"] for r in rows], ["5.Ж"])
        self.assertEqual({p["kind"]: p["status"] for p in await self.problems()}, {"doc_order": "redirected", "complaint": "open"})

    async def test_t40_old_delivery_settings_ignored(self):
        await db.pool().execute("INSERT INTO settings(key, value) VALUES ('DOC_ORDER', 'true'), ('bot_delivery', 'true')")
        await settings.load()
        with self.assertRaises(KeyError):
            await settings.set_value("DOC_ORDER", True)
        out = await self.describe("Нужна справка 2-НДФЛ для банка.")
        self.assertEqual(out, [T("SELF_SERVICE")])
        self.assertFalse([k for k in texts._texts if "DELIVERY" in k])

    async def test_t79_complaint_and_thanks(self):
        await self.begin("Директор нахамил мне при всех. Хочу поблагодарить кассира Лену за помощь.")
        await self.to_card()
        out = await self.finish()
        self.assertIn(T("REGISTERED", appeal_number="ОБР-000001"), out[-1])
        rows = (await self.packages())[0]["content"]["rows"]
        self.assertEqual([(r["kind"], r["order"]) for r in rows], [("complaint", 1), ("thanks", 2)])
        self.assertTrue({r["priority"] for r in rows} <= {"Критический", "Высокий", "Средний", "Низкий"})
        self.assertEqual(self.d.all_text().count(T("PHONE")), 1)

    async def test_a3_14_a3_15_thanks_and_suggestion(self):
        await self.both_modes("HR")
        for n, (code, key) in enumerate((("10.А", "THANKS_SENT"), ("12.А", "SUGGESTION_SENT"))):
            d = Dialog(self.engine, self.chat, code)
            await self.register("Спасибо кассиру Лене за помощь.", topic(code, "Спасибо кассиру Лене"), d=d)
            self.assertEqual(self.last(d), T(key))
            self.assertNotIn(T("PHONE"), d.all_text())
            pkg = (await self.packages())[-2:]
            self.assertEqual([(p["recipient_key"], p["content"]["rows"][0]["kind"]) for p in pkg],
                             [("HR", ("thanks", "suggestion")[n]), ("hub", ("thanks", "suggestion")[n])])

    async def test_a3_16_regulation_verbatim(self):
        out = await self.describe("Когда оплатят больничный?")
        answer = await self.fetchval("SELECT answer_text FROM regulations WHERE external_id = 'R001'")
        self.assertEqual((out[-1], self.d.labels()), (answer, ["Понятно", "Остался вопрос"]))
        out = await self.d.press("Понятно")
        self.assertEqual(out, [T("INFO_DONE")])
        self.assertEqual(await self.fetchval("SELECT count(public_sequence) FROM appeals"), 0)
        self.assertEqual(await self.packages(), [])

    async def test_a3_17_question_forwarded(self):
        await self.describe("Когда оплатят больничный?")
        out = await self.d.press("Остался вопрос")
        self.assertEqual(out, [T("INFO_CLARIFY")])
        out = await self.d.send("Почему выплатили меньше?")
        self.assertEqual(out, [T("INFO_FORWARDED", appeal_number="ОБР-000001")])
        d2 = Dialog(self.engine, self.chat, "u2")
        out = await self.describe("Сколько дней отпуска мне положено?", d2)
        self.assertEqual(out, [T("INFO_NO_ANSWER", appeal_number="ОБР-000002")])
        for pkg in await self.packages():
            row = pkg["content"]["rows"][0]
            self.assertEqual(row["kind"], "question")
        self.assertIn("Почему выплатили меньше?", (await self.packages())[0]["content"]["rows"][0]["summary"])
        self.assertNotIn(T("PHONE"), self.d.all_text() + d2.all_text())
        self.assertNotIn("Вопрос решён?", self.d.all_text())

    async def test_question_with_file_asks_scope(self):
        self.file("f1", "Расчётный лист.png")
        await self.d.send("Сколько дней отпуска мне положено?", files=["f1"])
        await self.d.press(DONE)
        self.assertIn("Расчётный лист.png", self.now())
        out = await self.d.press(self.d.labels()[0])
        self.assertIn("ОБР-000001", out[-1])
        self.assertEqual((await self.packages())[0]["content"]["rows"][0]["files"], ["Расчётный лист.png"])

    async def test_a3_30_limits(self):
        for _ in range(3):
            await self.describe("Сколько дней отпуска мне положено?")
        self.assertEqual(await self.fetchval("SELECT count(public_sequence) FROM appeals"), 3)
        await settings.set_value("max_appeals_per_day", 2)
        d2 = Dialog(self.engine, self.chat, "u2")
        for _ in range(2):
            await self.describe("Сколько дней отпуска мне положено?", d2)
        await d2.send(SHORT)
        out = await d2.press("Создать новое")
        self.assertEqual(out, [T("LIMIT_APPEALS", limit=2)])
        self.assertEqual(await self.state(d2), "CLOSED")
        await self.fetch("UPDATE appeals SET registered_at = registered_at - interval '1 day'")
        await d2.send(SHORT)
        await d2.press("Создать новое")
        self.assertEqual(await self.state(d2), "DESCRIPTION_CHECK")


class NotListed(Case):
    """Расхождения, найденные при сверке кода с 02 и 17, без своей строки в 08."""

    async def test_hello_repeats_last_question(self):
        await self.begin(SHORT)
        question = self.now()
        out = await self.d.send("Здравствуйте")
        self.assertEqual(out, [T("DRAFT_CONTINUE"), question])
        out = await self.d.send("вечером")  # это ответ, а не приветствие
        self.assertNotIn(T("DRAFT_CONTINUE"), "".join(out))

    async def test_analysis_wait_notice(self):
        real = self.gateway.complete

        async def slow(messages):
            await asyncio.sleep(0.3)
            return await real(messages)
        self.gateway.complete = slow
        with mock.patch("ombudsman.interview.engine.WAIT_NOTICE_SEC", 0.05):
            out = await self.describe(SHORT)
        self.assertEqual(out[0], T("ANALYSIS_WAIT"))
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))

    async def test_message_during_ai_call_is_addition(self):
        await self.d.send(SHORT)
        real, started = self.gateway.complete, asyncio.Event()

        async def slow(messages):
            started.set()
            await asyncio.sleep(0.3)
            return await real(messages)
        self.gateway.complete = slow

        async def late():
            await started.wait()
            await self.engine.on_message("u1", "dm-u1", "late-1", "Ещё он кричал.", [])
        await asyncio.gather(self.d.press(DONE), late())
        self.gateway.complete = real
        self.assertEqual(self.last(), T("DESCRIPTION_APPENDED"))
        self.assertEqual((await self.state(), self.d.labels()), ("PROBLEM_LIST", texts.buttons("PROBLEMS_CHECK")))
        await self.d.press("Всё верно")
        self.assertEqual([m["text"] for m in self.gateway.sent("reconcile")["messages"]], ["Ещё он кричал."])

    async def test_merge_request_explained_once(self):
        await self.describe("Директор нахамил мне. Зарплату задержали.")
        out = await self.d.send("Это всё одна проблема")
        self.assertEqual(out[0], T("ONE_PROBLEM_NOTE"))
        self.assertIn("двух проблемах", out[1])

    async def test_braces_in_user_text(self):
        self.understand(topic("7.А", "нахамил", title="Хамство {summary}"))
        await self.describe("Директор нахамил {number}")
        await self.d.press("Всё верно")
        self.assertIn("Хамство {summary}", self.now())
        self.assertIn(q("7.А", "EVENT_DATE"), self.now())
