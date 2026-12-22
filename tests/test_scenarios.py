"""Ветки сценария приёма: экстренный путь, угроза, виды обращений, сроки, существующее обращение."""

from unittest import mock

from ombudsman import settings, texts
from ombudsman.interview import store
from tests.harness import BotTestCase, Dialog

T = texts.t
SHORT = "Директор нахамил мне при всех."


class Base(BotTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await settings.set_value("work_schedule", "Пн–Вс 00:00–24:00")

    def kbd_text(self, d: Dialog | None = None) -> str:
        d = d or self.d
        return self.chat.posts[d.keyboard()[0]]["text"]

    async def to_list(self, text=SHORT):
        await self.d.send(text)
        return await self.d.press(T("DESCRIPTION_DONE"))

    async def answer_all(self, d: Dialog | None = None):
        """Проходит опрос: «Мне неизвестно», «Материалов нет», первые варианты; доходит до карточек."""
        d = d or self.d
        for _ in range(40):
            text, labels = self.kbd_text(d), d.labels()
            if "Всё указано верно?" in text:
                return
            if "Мне неизвестно" in labels:
                await d.press("Мне неизвестно")
            elif "Материалов нет" in labels:
                await d.press("Материалов нет")
            elif "Дополнений нет" in labels:
                await d.press("Дополнений нет")
            elif labels == ["Да", "Нет"]:
                await d.press("Да")
            elif "Ко всем" in labels:
                await d.press("Ко всем")
            elif "Не передавать" in labels:
                await d.press("Не передавать")
            elif labels:
                await d.press(labels[0])
            else:
                await d.send("Ответ")
        self.fail("опрос не закончился: " + self.kbd_text(d))

    async def fill_profile(self, d: Dialog | None = None):
        d = d or self.d
        for _ in range(12):
            labels = d.labels()
            if "Данные верны" in labels:
                return
            if "Другой номер" in labels:
                await d.press("Да")
            elif "ММ" in labels:
                await d.press("ММ")
            else:
                last = self.chat.posts[self.chat.order[-1]]["text"]
                await d.send("+7 900 123-45-67" if "телефон" in last.lower() else "Казань, Лесная, 12")
        self.fail("анкета не закончилась")

    async def register_short(self, d: Dialog | None = None):
        d = d or self.d
        await d.send(SHORT)
        await d.press(T("DESCRIPTION_DONE"))
        await d.press("Всё верно")
        await self.answer_all(d)
        await d.press("Подтвердить")
        await self.fill_profile(d)
        return await d.press("Данные верны")


class Description(Base):
    async def test_short_then_appended_one_keyboard(self):
        out = await self.d.send("Привет")
        self.assertIn(T("GREETING"), out[-1])
        out = await self.d.send(SHORT)
        self.assertIn(T("DESCRIPTION_SHORT"), out[-1])
        self.assertIn("Здравствуйте", self.chat.posts[self.chat.order[0]]["text"])
        self.assertEqual(self.chat.posts[self.chat.order[0]]["keys"], [])  # красная кнопка снята
        out = await self.d.send("Это было вчера.")
        self.assertIn(T("DESCRIPTION_APPENDED"), out[-1])
        self.assertEqual(self.d.keyboards_visible(), 1)
        self.assertEqual(self.gateway.calls, [])

    async def test_text_in_first_message_skips_bare_greeting(self):
        out = await self.d.send("Здравствуйте! " + SHORT)
        self.assertEqual(len(out), 1)
        self.assertIn(T("GREETING_WITH_TEXT"), out[0])

    async def test_stale_button_does_not_change_state(self):
        await self.to_list()
        pid, keys = self.d.keyboard()
        await self.d.press("Всё верно")
        state = await self.fetchval("SELECT state FROM sessions")
        out = await self.d.press_stale(pid, keys[0])
        self.assertIn(T("STALE_ACTION"), out[-1])
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), state)

    async def test_forged_session_in_button_is_ignored(self):
        await self.to_list()
        other = Dialog(self.engine, self.chat, "u2")
        pid, keys = self.d.keyboard()
        ctx = {k: v for k, v in keys[0].items() if k not in ("label", "style")}
        resp = await self.engine.on_button("u2", other.channel, pid, ctx)
        self.assertEqual(resp, {"update": {"props": {"attachments": []}}})
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "PROBLEM_LIST")

    async def test_anonymity_request_explained(self):
        await settings.set_value("hotline_phone", "8 800 000-00-00")
        await self.d.send("Привет")
        out = await self.d.send("Хочу анонимно сообщить: " + SHORT)
        self.assertTrue(any("8 800 000-00-00" in m for m in out))

    async def test_voice_transcribed_and_marked(self):
        self.chat.files["v1"] = {"name": "voice.ogg", "mime_type": "audio/ogg; x-purpose=voice", "size": 1000}
        self.chat.transcripts["v1"] = SHORT
        out = await self.d.send("", files=["v1"])
        self.assertIn(T("DESCRIPTION_SHORT"), out[-1])
        row = (await self.fetch("SELECT text, text_source, voice_file_id FROM messages WHERE direction = 'in'"))[0]
        self.assertEqual((row["text"], row["text_source"], row["voice_file_id"]), (SHORT, "voice_transcription", "v1"))

    async def test_voice_without_text(self):
        self.chat.files["v1"] = {"name": "voice.ogg", "mime_type": "audio/ogg; x-purpose=voice-e2ee", "size": 1000}
        self.chat.files["v2"] = {"name": "voice.ogg", "mime_type": "audio/ogg; x-purpose=voice", "size": 1000}
        await self.d.send("Привет")
        for fid in ("v1", "v2"):
            out = await self.d.send("", files=[fid])
            self.assertEqual(out, [T("VOICE_NO_TEXT")])
            self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "DESCRIPTION")

    async def test_duplicate_post_event_ignored(self):
        await self.engine.on_message("u1", "dm-u1", "same-post", SHORT, [])
        await self.engine.on_message("u1", "dm-u1", "same-post", SHORT, [])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM messages WHERE direction = 'in'"), 1)
        self.assertEqual(len(self.d.new()), 1)

    async def test_long_message_rejected(self):
        await settings.set_value("max_description_chars", 20)
        await self.d.send("Привет")
        out = await self.d.send(SHORT + " Ещё раз повторю: " + SHORT)
        self.assertEqual(out, [T("DESCRIPTION_TOO_LONG", limit=20)])
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "DESCRIPTION")
        out = await self.d.send("Директор нахамил.")
        self.assertIn(T("DESCRIPTION_SHORT"), out[-1])

    async def test_message_limit(self):
        await settings.set_value("max_messages_per_hour", 2)
        await self.d.send("Привет")
        await self.d.send(SHORT)
        out = await self.d.send("Ещё")
        self.assertEqual(out, [T("LIMIT_MESSAGES")])


class Acceptance(Base):
    async def test_t88_threshold_boundary(self):
        await self.d.send("Привет")
        out = await self.d.send(" ".join(["слово"] * 49))
        self.assertIn(T("DESCRIPTION_SHORT"), out[-1])
        out = await self.d.send("пятидесятое")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])
        out = await self.d.send("пятьдесят первое")
        self.assertIn(T("DESCRIPTION_APPENDED"), out[-1])
        self.assertEqual(self.d.keyboards_visible(), 1)

    async def test_t95_threshold_config(self):
        for bad in (0, -5, 2.5, "50"):
            with self.assertRaises(ValueError):
                await settings.set_value("description_word_threshold", bad)
        settings._cache["description_word_threshold"] = None
        self.assertEqual(settings.word_threshold(), 50)
        await settings.set_value("description_word_threshold", 1)
        out = await self.d.send("Нахамил.")
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])

    async def test_t29_double_press_registers_once(self):
        import asyncio
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        await self.d.press("Подтвердить")
        await self.fill_profile()
        pid, keys = self.d.keyboard()
        key = next(k for k in keys if k["label"] == "Данные верны")
        ctx = {k: v for k, v in key.items() if k not in ("label", "style")}
        await asyncio.gather(self.engine.on_button("u1", "dm-u1", pid, dict(ctx)),
                             self.engine.on_button("u1", "dm-u1", pid, dict(ctx)))
        self.assertEqual(await self.fetchval("SELECT count(*) FROM appeals WHERE public_sequence IS NOT NULL"), 1)
        self.assertEqual(await self.fetchval("SELECT count(*) FROM delivery_packages"), 1)
        self.assertEqual(self.d.all_text().count("зарегистрировано"), 1)

    async def test_t70_new_catalog_does_not_affect_active_session(self):
        from ombudsman import catalog, db
        from tests.harness import CATALOG
        await self.to_list()
        old = await self.fetchval("SELECT catalog_version_id FROM sessions")
        async with db.pool().acquire() as conn:
            await catalog.apply(conn, catalog.parse(CATALOG.read_bytes()), "new.xlsx")
        await self.d.press("Всё верно")
        self.assertEqual(await self.fetchval("SELECT catalog_version_id FROM sessions"), old)
        d2 = Dialog(self.engine, self.chat, "u2")
        await d2.send(SHORT)
        await d2.press(T("DESCRIPTION_DONE"))
        new = await self.fetchval("SELECT catalog_version_id FROM sessions s JOIN users u ON u.id = s.user_id "
                                  "WHERE u.mm_user_id = 'u2'")
        self.assertNotEqual(new, old)

    async def test_t97_return_after_6_and_8_days(self):
        await self.register_short()
        await self.fetch("UPDATE appeals SET registered_at = now() - interval '6 days'")
        await self.fetch("UPDATE problems SET status = 'closed'")
        out = await self.d.send("Привет")
        self.assertIn(T("RECENT"), out[-1])  # закрытая проблема: неделя ещё не прошла
        await self.fetch("UPDATE sessions SET closed_at = now() WHERE closed_at IS NULL")
        await self.fetch("UPDATE appeals SET registered_at = now() - interval '8 days'")
        await self.fetch("UPDATE problems SET status = 'open'")
        out = await self.d.send("Привет")
        self.assertIn(T("RECENT"), out[-1])  # проблема ещё открыта
        await self.fetch("UPDATE sessions SET closed_at = now() WHERE closed_at IS NULL")
        await self.fetch("UPDATE problems SET status = 'closed'")
        out = await self.d.send("Привет")
        self.assertIn(T("GREETING"), out[-1])
        other = Dialog(self.engine, self.chat, "u2")
        out = await other.send("Привет")
        self.assertIn(T("GREETING"), out[-1])  # чужие обращения не видны


class Emergency(Base):
    async def test_button_phone_and_followup(self):
        await self.d.send("Привет")
        out = await self.d.press(T("EMERGENCY_BUTTON"))
        self.assertIn(T("EMERGENCY_START"), out[-1])
        out = await self.d.send("Меня сейчас бьют на складе.")
        self.assertIn(T("CRITICAL_PHONE"), out[-1])
        self.assertNotIn(T("CRITICAL_112"), "\n".join(out))  # 112 уже сказан в EMERGENCY_START
        out = await self.d.send("123")
        self.assertIn(T("INVALID_PHONE"), out[-1])
        out = await self.d.send("8 (900) 111-22-33")
        self.assertIn("Экстренное обращение ОБР-000001 зарегистрировано", out[0])
        self.assertIn(T("EMERGENCY_FOLLOWUP"), out[-1])
        pkg = (await self.fetch("SELECT kind, content FROM delivery_packages"))[0]
        self.assertEqual(pkg["kind"], "EMERGENCY")
        self.assertEqual(pkg["content"]["rows"][0]["number"], "ОБР-000001-1-Кадры")  # у экстренной нет знаменателя (03, R04)
        phone = await self.fetchval("SELECT phone FROM applicant_profiles")
        self.assertEqual(phone, "+7 900 111-22-33")
        await self.d.send("Он ушёл, я в подсобке.")
        events = await self.fetch("SELECT kind FROM delivery_packages ORDER BY created_at")
        self.assertEqual([e["kind"] for e in events], ["EMERGENCY", "FOLLOWUP"])
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "FOLLOWUP_INPUT")
        out = await self.d.press("Завершить дополнение")
        self.assertIn(T("FOLLOWUP_FINISHED"), out[-1])
        out = await self.d.send("Привет")
        self.assertIn(T("RECENT"), out[-1])

    async def test_phone_timeout_registers_without_phone(self):
        await self.d.send("Привет")
        await self.d.press(T("EMERGENCY_BUTTON"))
        await self.d.send("Меня сейчас бьют на складе.")
        await self.engine.chat.send("x", "x")
        await self.fetch("UPDATE timers SET due_at = now() - interval '1 second' WHERE kind = 'emergency_phone'")
        for timer in await store.due_timers():
            await self.engine.on_timer(timer)
        self.assertIn("Экстренное обращение ОБР-000001", self.d.all_text())
        self.assertTrue(await self.fetchval("SELECT needs_manual_review FROM problems"))

    async def test_offhours_text(self):
        await settings.set_value("non_working_dates", [store.now().astimezone(
            __import__("zoneinfo").ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y")])
        await self.d.send("Привет")
        await self.d.press(T("EMERGENCY_BUTTON"))
        await self.d.send("Меня сейчас бьют на складе.")
        out = await self.d.send("+79001112233")
        self.assertIn("нерабочее время", out[0])

    async def test_not_confirmed_continues(self):
        await self.d.send("Привет")
        await self.d.press(T("EMERGENCY_BUTTON"))
        out = await self.d.send(SHORT)
        self.assertIn(T("EMERGENCY_NOT_CONFIRMED"), "\n".join(out))
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))

    async def test_danger_in_normal_description_uses_known_phone(self):
        await self.register_short()
        d2 = self.d
        await d2.send("Привет")
        await d2.press("Создать новое")
        await d2.send("Прямо сейчас директор угрожает мне и не выпускает из кабинета.")
        out = await d2.press(T("DESCRIPTION_DONE"))
        self.assertIn(T("CRITICAL_112"), "\n".join(out))
        self.assertIn("+7 900 123-45-67", out[-1])
        out = await d2.press("Да")
        self.assertIn("Экстренное обращение ОБР-000002", out[0])

    async def test_unclear_danger_asks_once_more_then_list(self):
        await self.to_list("Боюсь идти на смену. " + SHORT)
        self.assertEqual(self.d.labels(), texts.buttons("CHECK_DANGER"))
        out = await self.d.send("не знаю")
        self.assertIn(T("CHECK_DANGER_REPEAT"), out[-1])
        out = await self.d.send("всё ещё не знаю")
        self.assertEqual(out, [])
        await self.d.press("Нет")
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))

    async def test_other_topics_after_emergency(self):
        await self.d.send("Привет")
        await self.d.press(T("EMERGENCY_BUTTON"))
        await self.d.send("Меня сейчас бьют на складе. И зарплату задержали на неделю.")
        out = await self.d.send("+79001112233")
        self.assertIn("«Задержка зарплаты»", out[-1])
        await self.d.press("Оформить сейчас")
        self.assertIn("2. С ваших слов, и зарплату задержали на неделю", self.kbd_text())  # номер 1 закреплён за экстренной

    async def test_other_topics_declined_gives_followup_with_exit(self):
        await self.d.send("Привет")
        await self.d.press(T("EMERGENCY_BUTTON"))
        await self.d.send("Меня сейчас бьют на складе. И зарплату задержали на неделю.")
        await self.d.send("+79001112233")
        out = await self.d.press("Не нужно")
        self.assertIn("Проблема 1", out[-1])
        self.assertEqual(self.d.labels(), ["Завершить дополнение"])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM problems WHERE status = 'removed'"), 1)


class Kinds(Base):
    async def test_doc_order_self_service_closes(self):
        await self.d.send("Привет")
        out = await self.to_list("Нужна справка 2-НДФЛ для банка.")
        self.assertIn(T("SELF_SERVICE"), out[-1])
        self.assertIsNotNone(await self.fetchval("SELECT closed_at FROM sessions"))

    async def test_offtopic(self):
        out = await self.to_list("Какая завтра погода в Казани.")
        self.assertIn(T("OFF_TOPIC"), out[-1])
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "DESCRIPTION_CHECK")

    async def test_question_with_regulation_understood(self):
        out = await self.to_list("Когда выплатят больничный?")
        self.assertEqual(out[-1], await self.fetchval("SELECT answer_text FROM regulations WHERE external_id = 'R001'"))
        self.assertEqual(self.d.labels(), ["Понятно", "Остался вопрос"])
        out = await self.d.press("Понятно")
        self.assertIn(T("INFO_DONE"), out[0])
        self.assertIsNotNone(await self.fetchval("SELECT closed_at FROM sessions"))
        self.assertEqual(await self.fetchval("SELECT status FROM problems"), "redirected")
        self.assertEqual(await self.fetchval("SELECT count(*) FROM delivery_packages"), 0)

    async def test_question_clarified_forwarded(self):
        await self.to_list("Когда выплатят больничный?")
        await self.d.press("Остался вопрос")
        out = await self.d.send("Почему мне выплатили меньше?")
        self.assertIn("Вопрос ОБР-000001 передан специалистам", out[-1])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM applicant_profiles"), 1)

    async def test_text_instead_of_info_button_is_clarification(self):
        await self.to_list("Когда выплатят больничный?")
        out = await self.d.send("А почему выплатили меньше?")
        self.assertIn("Вопрос ОБР-000001 передан специалистам", out[-1])

    async def test_text_instead_of_shared_fact_button_repeats_keys(self):
        from tests.test_flow import DETAIL
        await self.to_list(DETAIL)
        await self.d.press("Всё верно")
        out = await self.d.send("не помню")
        self.assertIn(T("CHECK_DANGER_REPEAT"), out[-1])
        self.assertEqual(self.d.labels(), ["Да", "Нет"])
        await self.d.press("Да")
        self.assertIn("Обсуждаем проблему 1", self.kbd_text())

    async def test_question_without_regulation(self):
        out = await self.to_list("Сколько дней отпуска мне положено?")
        self.assertIn("Готового ответа на ваш вопрос нет", out[-1])

    async def test_thanks_without_profile(self):
        await self.to_list("Хочу поблагодарить кассира Лену за помощь.")
        await self.d.press("Всё верно")
        await self.answer_all()
        out = await self.d.press("Подтвердить")
        self.assertIn(T("THANKS_SENT"), out[-1])
        self.assertNotIn(T("PHONE"), self.d.all_text())

    async def test_list_remove_and_add(self):
        from tests.test_flow import DETAIL
        await self.to_list(DETAIL)
        await self.d.press("Убрать проблему")
        self.assertEqual(self.d.labels(), ["1", "2", "3"])
        out = await self.d.press("2")
        self.assertIn(T("LIST_REMOVED", n=2), out[0])
        self.assertIn("двух проблемах", out[-1])
        await self.d.press("Добавить проблему")
        out = await self.d.send("Ещё зарплату задержали на неделю.")
        self.assertIn("трёх проблемах", out[-1])
        self.assertIn("зарплату задержали", out[-1])
        await self.d.press("Всё верно")
        codes = [r["code"] for r in await self.fetch(
            "SELECT c.code FROM problems p JOIN categories c ON c.id = p.category_id "
            "WHERE p.status = 'draft' ORDER BY p.position")]
        self.assertEqual(codes, ["7.А", "5.Е", "5.Ж"])

    async def test_ai_unavailable_fallback(self):
        self.gateway.fail_stages = {"analysis", "reconcile", "review", "summaries"}
        out = await self.to_list()
        self.assertIn(T("AI_UNAVAILABLE"), "\n".join(out))
        self.assertIn("Когда это произошло?", out[-1])
        await self.answer_all()
        self.assertTrue(await self.fetchval("SELECT needs_manual_review FROM problems"))

    async def test_broken_json_is_retried_once(self):
        self.gateway.broken_json = {"analysis"}
        await self.to_list()
        runs = [r["outcome"] for r in await self.fetch("SELECT outcome FROM ai_runs ORDER BY created_at")]
        self.assertEqual(runs, ["invalid", "ok"])
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))


class Cards(Base):
    async def test_edit_answer_creates_version(self):
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        out = await self.d.press("Исправить")
        self.assertIn("Описание проблемы", out[-1])
        await self.d.send("1")
        out = await self.d.send("8 декабря")
        self.assertIn(T("CARD_CHANGED"), out[-1])
        self.assertGreaterEqual(await self.fetchval("SELECT count(*) FROM answer_versions"), 2)

    async def test_wrong_item_number(self):
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        await self.d.press("Исправить")
        out = await self.d.send("99")
        self.assertIn(T("INVALID_ITEM_NUMBER"), out[-1])

    async def test_withdraw_only_problem_then_pass_cancelled(self):
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        await self.d.press("Убрать проблему")
        out = await self.d.press("Убрать")
        self.assertIn(T("CANCELLED_NOTICE", n=1), out[0])
        self.assertEqual(self.d.labels(), texts.buttons("CANCEL_ONLY"))
        out = await self.d.press("Передать")
        self.assertIn("ОБР-000001", out[-1])
        row = (await self.fetch("SELECT content FROM delivery_packages"))[0]["content"]["rows"][0]
        self.assertEqual(row["priority"], "Отменено")

    async def test_text_on_card_asks_addition(self):
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        out = await self.d.send("Ещё он кричал на меня неделю назад.")
        self.assertEqual(self.d.labels(), texts.buttons("CARD_ADDITION_CHECK"))
        out = await self.d.press("Добавить")
        self.assertIn(T("CARD_CHANGED"), out[-1])
        self.assertIn("кричал", out[-1])

    async def test_early_file_scope(self):
        self.chat.files["f1"] = {"name": "Скриншот.png", "mime_type": "image/png", "size": 1000}
        await self.d.send(SHORT, files=["f1"])
        await self.d.press(T("DESCRIPTION_DONE"))
        await self.d.press("Всё верно")
        for _ in range(10):
            if "Не передавать" in self.d.labels():
                break
            await self.d.press("Мне неизвестно" if "Мне неизвестно" in self.d.labels() else self.d.labels()[0])
        self.assertIn("Скриншот.png", self.kbd_text())
        self.assertNotIn("Ко всем", self.d.labels())  # проблема одна
        await self.d.press(self.d.labels()[0])
        self.assertIn("Файлы: «Скриншот.png»", self.kbd_text())

    async def test_profile_tag_field_inaccuracy_comment(self):
        await self.to_list()
        await self.d.press("Всё верно")
        await self.answer_all()
        await self.d.press("Подтвердить")
        await self.fill_profile()
        await self.d.press("Исправить")
        out = await self.d.send("1")
        self.assertIn(T("PROFILE_INACCURACY"), out[-1])
        await self.d.send("Фамилия в профиле с ошибкой: Соколова")
        await self.d.press("Данные верны")
        comment = await self.fetchval("SELECT inaccuracy_comment FROM applicant_profiles")
        self.assertIn("Соколова", comment)


class Routing(Base):
    async def test_hub_and_departments_packages(self):
        await settings.set_value("routing_mode", "hub_and_departments")
        await self.fetch("UPDATE departments SET connected_at = now() WHERE key = 'HR'")
        await self.register_short()
        rows = await self.fetch("SELECT recipient_key FROM delivery_packages ORDER BY recipient_key")
        self.assertEqual([r["recipient_key"] for r in rows], ["HR", "hub"])

    async def test_not_connected_department_goes_to_hub_only(self):
        await settings.set_value("routing_mode", "hub_and_departments")
        await self.register_short()
        rows = await self.fetch("SELECT recipient_key FROM delivery_packages")
        self.assertEqual([r["recipient_key"] for r in rows], ["hub"])


class Timers(Base):
    async def fire(self, kind):
        await self.fetch("UPDATE timers SET due_at = now() - interval '1 second' WHERE kind = $1 AND state = 'pending'", kind)
        for timer in await store.due_timers():
            await self.engine.on_timer(timer)
        return self.d.new()

    async def test_warnings_and_timeout(self):
        await self.d.send("Привет")
        await self.d.send(SHORT)
        kinds = {r["kind"] for r in await self.fetch("SELECT kind FROM timers WHERE state = 'pending'")}
        self.assertEqual(kinds, {"draft_warning_1", "draft_warning_2", "draft_timeout"})
        out = await self.fire("draft_warning_1")
        self.assertEqual(out, [T("DRAFT_WARNING")])
        out = await self.fire("draft_warning_2")
        self.assertIn("Через 4 ч", out[0])
        pid, _ = self.d.keyboard()
        out = await self.fire("draft_timeout")
        self.assertIn(T("DRAFT_STOPPED"), out[-1])
        self.assertIn(T("BUTTONS_EXPIRED"), self.chat.posts[pid]["text"])
        self.assertEqual(self.chat.posts[pid]["keys"], [])
        self.assertEqual(await self.fetchval("SELECT state FROM sessions"), "ABANDONED")
        out = await self.d.send("Привет")
        self.assertIn(T("GREETING"), out[-1])

    async def test_activity_moves_timers(self):
        await self.d.send(SHORT)
        due1 = await self.fetchval("SELECT due_at FROM timers WHERE kind = 'draft_timeout'")
        await self.d.send("Ещё деталь.")
        due2 = await self.fetchval("SELECT due_at FROM timers WHERE kind = 'draft_timeout'")
        self.assertGreater(due2, due1)

    async def test_test_time_scale(self):
        with mock.patch("ombudsman.settings.TEST_TIME_SCALE", 3600):
            await self.d.send(SHORT)
        seconds = await self.fetchval("SELECT extract(epoch FROM due_at - now()) FROM timers WHERE kind = 'draft_timeout'")
        self.assertLess(seconds, 60)


class Recent(Base):
    async def open_recent(self):
        await self.register_short()
        out = await self.d.send("Добрый день")
        self.assertIn(T("RECENT"), out[-1])
        await self.d.press("По существующему обращению")
        label = self.d.labels()[0]
        self.assertTrue(label.startswith("ОБР-000001 · "))
        await self.d.press(label)

    async def test_status_request_with_cooldown(self):
        await self.open_recent()
        out = await self.d.press("Запросить статус")
        self.assertIn(T("STATUS_REQUESTED"), out[-1])
        await self.d.send("Привет")
        await self.d.press("По существующему обращению")
        await self.d.press(self.d.labels()[0])
        out = await self.d.press("Запросить статус")
        self.assertIn("уже передан", out[-1])
        kinds = [r["kind"] for r in await self.fetch("SELECT kind FROM delivery_packages ORDER BY created_at")]
        self.assertEqual(kinds.count("STATUS_REQUEST"), 1)

    async def test_followup(self):
        await self.open_recent()
        out = await self.d.press("Дополнить информацию")
        self.assertIn("Проблема 1", out[-1])
        await self.d.send("Вспомнил: это было при покупателях.")
        out = await self.d.press("Завершить дополнение")
        self.assertIn(T("FOLLOWUP_FINISHED"), out[-1])
        kinds = [r["kind"] for r in await self.fetch("SELECT kind FROM delivery_packages ORDER BY created_at")]
        self.assertEqual(kinds, ["INITIAL", "FOLLOWUP"])

    async def test_withdraw(self):
        await self.open_recent()
        await self.d.press("Отозвать обращение")
        out = await self.d.press("Отозвать")
        self.assertIn("Хорошо, ваше обращение ОБР-000001 отозвано.", out[-1])
        self.assertEqual(await self.fetchval("SELECT status FROM problems"), "withdrawn")
        self.assertEqual(await self.fetchval("SELECT count(*) FROM withdrawal_items"), 1)

    async def test_text_in_recent_menu_returns_to_choice(self):
        await self.open_recent()
        out = await self.d.send("Ещё грузчик вынес коробки кофе со склада.")
        self.assertIn(T("RECENT"), out[-1])
        await self.d.press("Создать новое")
        self.assertIn(T("DESCRIPTION_SHORT"), self.kbd_text())

    async def test_new_appeal_from_recent_keeps_text(self):
        await self.register_short()
        await self.d.send("Ещё грузчик вынес коробки кофе со склада.")
        await self.d.press("Создать новое")
        self.assertIn(T("DESCRIPTION_SHORT"), self.kbd_text())

    async def test_appeal_limit(self):
        await settings.set_value("max_appeals_per_day", 1)
        await self.register_short()
        await self.d.send("Привет")
        self.assertEqual(await self.d.press("Создать новое"), [T("LIMIT_APPEALS", limit=1)])
        await self.d.send("Привет")  # существующее обращение доступно и при достигнутом пределе
        await self.d.press("По существующему обращению")
        self.assertTrue(self.d.labels()[0].startswith("ОБР-000001"))


class TestMode(Base):
    async def test_notes_as_quotes(self):
        with mock.patch("ombudsman.interview.engine.TEST_MODE", True):
            await self.to_list()
            text = self.kbd_text()
            self.assertIn("> 🧪 ", text)
            self.assertIn("ИИ, этап analysis", text)
            await self.d.press("Всё верно")
            await self.answer_all()
            await self.d.press("Подтвердить")
            await self.fill_profile()
            out = await self.d.press("Данные верны")
        self.assertIn("ОБР-000001-1/1-Кадры", "\n".join(out))

    async def test_no_notes_by_default(self):
        await self.to_list()
        self.assertNotIn("🧪", self.d.all_text())
