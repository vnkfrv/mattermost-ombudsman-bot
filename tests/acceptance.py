"""Помощники приёмочных тестов: управляемый разбор ИИ, проход опроса до нужного места, выборки из БД."""

import json

from ombudsman import catalog, settings, texts
from ombudsman.interview import store
from tests.harness import CATALOG, Dialog
from tests.test_scenarios import Base

T = texts.t
SNAP = catalog.parse(CATALOG.read_bytes()).snapshot()
PHONE = "+7 900 123-45-67"


def q(code: str, qid: str) -> str:
    """Текст вопроса каталога."""
    return next(x["text"] for x in SNAP["types"][code]["questions"] if x["qid"] == qid)


def topic(code: str | None = "7.А", quote: str = "", **kw) -> dict:
    kind = SNAP["types"][code]["kind"] if code else "complaint"
    title = kw.pop("title", f"Тема {code or 'без кода'}")
    return {"tid": "t1", "kind": kind, "code": code, "code_candidates": [], "title": title, "restatement": f"Суть темы {title}.",
            "quotes": [{"message": "m1", "text": quote}] if quote else [], "regulation": None, "danger": "none", **kw}


class Case(Base):
    def understand(self, *topics: dict, danger: str = "none", language: str = "ru"):
        """Ответ первичного разбора. Остальные этапы идут по правилам поддельной модели."""
        result = {"language": language, "danger": danger, "danger_reason": "", "topics": [
            {**t, "tid": f"t{i}"} for i, t in enumerate(topics, 1)]}
        self.gateway.patch["analysis"] = lambda data, _: json.loads(json.dumps(result))

    def know(self, *answers: tuple, shared: tuple = (), **extra):
        """Ответ сверки: (проблема, вопрос, значение и цитата) и общие факты (роль, проблемы, значение)."""
        def patch(data, _):
            asked = {(p["pid"], x["qid"]) for p in data["problems"] for x in p["questions"]}
            return {"answers": [{"pid": p, "qid": qid, "state": "answered", "value": v, "message": "m1", "quote": v}
                                for p, qid, v in answers if (p, qid) in asked],
                    "shared": [{"role": r, "pids": p, "value": v} for r, p, v in shared], "danger": "none", **extra}
        self.gateway.patch["reconcile"] = patch

    def review(self, *rounds: dict):
        """Ответы проверок по раундам; дальше — пусто."""
        left = list(rounds)
        self.gateway.patch["review"] = lambda data, _: {"questions": [], "new_topics": [], "danger": "none",
                                                        **(left.pop(0) if left else {})}

    async def describe(self, text: str, d: Dialog | None = None) -> list[str]:
        """Описание и «Я всё написал»; дальше — список проблем либо экстренный путь."""
        d = d or self.d
        out = await d.send(text)
        if T("RECENT") in out[-1]:
            await d.press("Создать новое")
        return await d.press(T("DESCRIPTION_DONE"))

    async def begin(self, text: str, *topics: dict) -> str:
        """До первого вопроса после подтверждённого списка."""
        if topics:
            self.understand(*topics)
        await self.describe(text)
        await self.d.press("Всё верно")
        return self.now()

    def last(self, d: Dialog | None = None) -> str:
        channel = (d or self.d).channel
        return next(self.chat.posts[p]["text"] for p in reversed(self.chat.order) if self.chat.posts[p]["channel"] == channel)

    def now(self, d: Dialog | None = None) -> str:
        """Сообщение с действующими кнопками; вопрос без кнопок — просто последнее."""
        return self.kbd_text(d) if (d or self.d).labels() else self.last(d)

    async def until(self, needle: str, answers: dict | None = None, d: Dialog | None = None, prefix: str = "") -> str:
        """Отвечает, пока на экране не появится needle. answers — {фрагмент вопроса: ответ или кнопка}."""
        d = d or self.d
        for _ in range(70):
            text, labels = self.now(d), d.labels()
            if needle in text:
                return text
            reply = next((v for k, v in (answers or {}).items() if k in text), None)
            if reply is None:
                reply = next((prefix + x for x in ("Мне неизвестно", "Материалов нет", "Дополнений нет", "Подтвердить", "Да", "ММ",
                                                   "Не передавать") if prefix + x in labels), None)
            if reply is None:
                reply = PHONE if "телефон" in text.lower() else "Казань, Лесная, 12"
            await (d.press(reply) if reply in labels else d.send(reply))
        self.fail(f"не дошли до «{needle}»: {self.now(d)}")

    async def to_card(self, answers: dict | None = None, d: Dialog | None = None) -> str:
        return await self.until("Всё указано верно?", answers, d)

    async def confirm_cards(self, d: Dialog | None = None):
        d = d or self.d
        while "Подтвердить" in d.labels():
            await d.press("Подтвердить")

    async def finish(self, d: Dialog | None = None) -> list[str]:
        """От карточек до регистрации."""
        d = d or self.d
        await self.confirm_cards(d)
        if await self.state(d) != "CLOSED":
            await self.fill_profile(d)
            return await d.press("Данные верны")
        return [self.last(d)]

    async def register(self, text: str, *topics: dict, d: Dialog | None = None) -> list[str]:
        d = d or self.d
        if topics:
            self.understand(*topics)
        await self.describe(text, d)
        if "Всё верно" in d.labels():
            await d.press("Всё верно")
        await self.to_card(d=d)
        return await self.finish(d)

    async def state(self, d: Dialog | None = None) -> str:
        return await self.fetchval("SELECT s.state FROM sessions s JOIN users u ON u.id = s.user_id WHERE u.mm_user_id = $1 "
                                   "ORDER BY s.created_at DESC LIMIT 1", (d or self.d).user)

    async def packages(self, kind: str | None = None) -> list[dict]:
        rows = await self.fetch("SELECT recipient_key, kind, content FROM delivery_packages ORDER BY created_at, recipient_key")
        return [r for r in rows if kind in (None, r["kind"])]

    async def problems(self) -> list[dict]:
        return await self.fetch("SELECT p.*, c.code FROM problems p LEFT JOIN categories c ON c.id = p.category_id ORDER BY p.position")

    async def answers(self, code: str) -> dict:
        """{ID вопроса или вопрос@область: (состояние, значение)} проблемы с этим кодом."""
        rows = await self.fetch(
            "SELECT q.* FROM question_instances q JOIN problems p ON p.id = q.problem_id JOIN categories c ON c.id = p.category_id "
            "WHERE c.code = $1 ORDER BY q.position, q.scope_key", code)
        return {(r["question_ext_id"] or r["prompt_snapshot"]) + (f"@{r['scope_key']}" if r["scope_key"] else ""):
                (r["state"], r["value"]) for r in rows}

    async def fire(self, kind: str) -> list[str]:
        await self.fetch("UPDATE timers SET due_at = now() - interval '1 second' WHERE kind = $1 AND state = 'pending'", kind)
        for timer in await store.due_timers():
            await self.engine.on_timer(timer)
        return self.d.new()

    def file(self, fid: str, name: str = "", size: int = 1000, mime: str = "image/png"):
        self.chat.files[fid] = {"name": name or f"{fid}.png", "mime_type": mime, "size": size}
        return fid

    async def both_modes(self, *connected: str):
        await settings.set_value("routing_mode", "hub_and_departments")
        await self.fetch("UPDATE departments SET connected_at = now() WHERE key = ANY($1)", list(connected))
