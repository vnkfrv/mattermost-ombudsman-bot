"""Сквозные сценарии приёма обращения (V3/10_Диалог.html, 02 §1, 08)."""

from ombudsman import texts
from tests.harness import BotTestCase

T = texts.t
DETAIL = ("Я работаю кассиром в магазине в Казани на Лесной, 12. 9 декабря после смены в подсобке нашего магазина "
          "директор толкнул меня и ударил по плечу. Такое случилось впервые. Это видела кассир Лена. Сейчас я в безопасности.\n\n"
          "Ещё я видел, как наш грузчик вынес через служебный выход две коробки кофе из запасов магазина и положил их в "
          "багажник машины. Не знаю, было ли у него разрешение.\n\n"
          "И с 2 декабря жду справку о зарплате за сентябрь, октябрь и ноябрь. Подал одну заявку в Help, она до сих пор "
          "открыта. Исполнитель не указан. Прошу разобраться с задержкой, повторно заказывать справку не надо.")


class DetailedFlow(BotTestCase):
    async def answer_until_addition(self):
        """Отвечает на основные вопросы по порядку, пока не дойдёт до свободного дополнения."""
        answers = {
            "Укажите ФИО": "Громов Павел Викторович.",
            "Когда произошло": "Это было 8 декабря, примерно в половине восьмого вечера.",
            "В каком состоянии": "Не знаю, вернули их или нет.",
            "единичный случай": "Видел только один раз.",
            "Кто мог наблюдать": "Во дворе со мной был охранник Денис. Фамилии не знаю.",
            "предыдущем обращении": "Только автоматическое письмо, что заявку приняли. Больше ничего.",
        }
        for _ in range(20):
            last = self.chat.posts[self.d.keyboard()[0]]["text"]
            if T("FREE_ADDITION") in last:
                return
            if "подтверждающие материалы" in last:
                if "Действия директора" in self.d.all_text().split("подтверждающие материалы")[-2][-400:] and \
                        "Проблема 1" in last or "Обсуждаем проблему 1" in last:
                    await self.d.press("Материалов нет")
                else:
                    self.chat.files["f-photo"] = {"name": "Служебный выход.jpg", "mime_type": "image/jpeg", "size": 842000}
                    await self.d.send("Вот файл.", files=["f-photo"])
                continue
            for k, v in answers.items():
                if k in last:
                    if v == "Громов Павел Викторович." and "Проблема 2" in last:
                        await self.d.press("Мне неизвестно")
                    else:
                        await self.d.send(v)
                    break
            else:
                self.fail("неожиданный вопрос: " + last)

    async def test_detailed_three_problems(self):
        out = await self.d.send("Здравствуйте!")
        self.assertIn(T("GREETING"), out[-1])
        self.assertEqual(self.d.labels(), [T("EMERGENCY_BUTTON")])
        out = await self.d.send(DETAIL)
        # Приветствие отредактировано: красная кнопка снята, одна клавиатура (решение 3.12).
        self.assertEqual(self.d.keyboards_visible(), 1)
        self.assertIn(T("DESCRIPTION_DETAILED"), out[-1])
        self.assertEqual(self.d.labels(), [T("DESCRIPTION_DONE")])
        self.assertEqual(self.gateway.calls, [])  # до «Я всё написал» ИИ не вызывается (T05)
        out = await self.d.press(T("DESCRIPTION_DONE"))
        listing = out[-1]
        self.assertIn("трёх проблемах", listing)
        self.assertEqual(self.d.labels(), texts.buttons("PROBLEMS_CHECK"))
        out = await self.d.press("Всё верно")
        problems = await self.fetch("SELECT p.title, c.code FROM problems p LEFT JOIN categories c ON c.id = p.category_id "
                                    "ORDER BY position")
        self.assertEqual([p["code"] for p in problems], ["7.А", "8.Б", "5.Е"])
        # Общий факт: место кражи подтверждается одним вопросом (решение 3.3).
        self.assertIn("в одном месте", out[-1])
        out = await self.d.press("Да")
        self.assertIn("Обсуждаем проблему 1", out[-1])
        self.assertIn("Вопрос 1 из 2", out[-1])
        await self.answer_until_addition()
        text = self.d.all_text()
        self.assertIn("Обсуждаем проблему 2", text)
        self.assertIn("Вопрос 1 из 6", text)
        self.assertNotIn("Где произошла ситуация", text)  # место подтверждено общим фактом
        await self.d.send("Во дворе над дверью есть камера. И я нашёл номер заявки на справку, если нужен.")
        last = self.d.new()
        self.assertIn("Уточнение 1 из 2", self.chat.posts[self.d.keyboard()[0]]["text"])
        await self.d.send("Над служебным выходом, со стороны парковки.")
        await self.d.send("HELP-48172")
        card = self.chat.posts[self.d.keyboard()[0]]["text"]
        self.assertIn("Проблема 1. Действия директора", card)
        self.assertIn("Ваши слова: «9 декабря после смены в подсобке нашего магазина директор толкнул меня и ударил по плечу»", card)
        await self.d.press("Подтвердить")
        await self.d.press("Подтвердить")
        card3 = self.chat.posts[self.d.keyboard()[0]]["text"]
        self.assertIn(T("LAST_SUMMARY_HINT"), card3)
        out = await self.d.press("Подтвердить")
        # Телефона в профиле нет — спрашиваем, должность и ФИО из Tag.
        self.assertIn(T("PHONE"), out[-1])
        out = await self.d.send("+7 900 123-45-67")
        self.assertIn(T("WORKPLACE"), out[-1])  # должность есть в Tag — не спрашивается
        while T("PROFILE_CHECK").split(" {profile}")[0] not in self.chat.posts[self.d.keyboard()[0]]["text"]:
            last = self.chat.posts[self.d.keyboard()[0]]["text"]
            if "формат" in last.lower():
                await self.d.press("ММ")
            else:
                await self.d.send("Казань, ул. Лесная, 12")
        check = self.chat.posts[self.d.keyboard()[0]]["text"]
        self.assertIn("ФИО — Соколов Андрей · из профиля", check)
        out = await self.d.press("Данные верны")
        self.assertIn("Обращение ОБР-000001 зарегистрировано.", out[-1])
        rows = await self.fetch("SELECT final_order, status FROM problems ORDER BY final_order")
        self.assertEqual([(r["final_order"], r["status"]) for r in rows], [(1, "open"), (2, "open"), (3, "open")])
        pkgs = await self.fetch("SELECT recipient_key, kind, content FROM delivery_packages")
        self.assertEqual([(p["recipient_key"], p["kind"]) for p in pkgs], [("hub", "INITIAL")])
        numbers = [r["number"] for r in pkgs[0]["content"]["rows"]]
        self.assertEqual(numbers, ["ОБР-000001-1/3-Кадры", "ОБР-000001-2/3-СБ", "ОБР-000001-3/3-Бухгалтерия"])
        self.assertEqual(await self.fetchval("SELECT count(*) FROM outbox"), 1)
        # Один чат ИИ: каждый вызов несёт всю историю (решение 3.2). Вызовов не больше 10.
        stages = [s for s, _ in self.gateway.calls]
        self.assertEqual(stages[:2], ["analysis", "reconcile"])
        self.assertLessEqual(len(stages), 10)
        sizes = [n for _, n in self.gateway.calls]
        self.assertEqual(sizes, sorted(sizes))
