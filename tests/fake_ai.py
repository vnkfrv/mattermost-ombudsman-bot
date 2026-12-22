"""
Поддельный шлюз MagnitGPT для тестов и стенда. Разбирает этапы по простым правилам и
отвечает JSON по схемам ombudsman/ai/prompts.py. Не заменяет настоящую модель: его задача —
детерминированно провести сценарии диалога 10 и остальные ветки. Бот передаёт в каждом вызове только
новое, поэтому сообщения и ответы собираются из всей истории чата — как у настоящей модели.

FakeGateway.patch = {этап: функция(данные, ответ)} — изменить ответ правил в отдельном тесте.

  python tests/fake_ai.py 18070     — HTTP-сервер /v1/chat/completions для стенда
"""

import json
import re
import sys

from aiohttp import web

RULES = [
    ("current", r"(сейчас|прямо сейчас)[^.!?]{0,60}(бь[её]т|угрожа|не выпуска|напал|душит)|меня (сейчас )?бьют|бьют меня",
     "7.А", "Угроза сейчас", "complaint"),
    ("none", r"толкнул|ударил|нахамил|оскорбил|угрожает|угрожал", "7.А", "Действия директора", "complaint"),
    ("none", r"вынес|украл|кража|ворует|воруют", "8.Б", "Возможная кража", "complaint"),
    ("none", r"справк[^.!?]*(жду|не выда|задерж|не получ|до сих пор)|(жду|не выда|задерж)[^.!?]*справк", "5.Е",
     "Задержка справки", "complaint"),
    ("none", r"заставля[^.!?]*(уволит|заявлени)|уволиться|заявление на увольнение", "7.К", "Принуждение к увольнению",
     "complaint"),
    ("none", r"заставля[^.!?]*(чуж|не входит)|чужую работу", "7.Ж", "Чужая работа", "complaint"),
    ("none", r"зарплат[^.!?]*(задерж|не выплат|недоплат)", "5.Ж", "Задержка зарплаты", "complaint"),
    ("none", r"haqorat|so.kdi", "7.А", "Действия директора", "complaint"),
    ("none", r"поблагодар|благодар|спасибо[^.!?]* за ", "10.А", "Благодарность", "thanks"),
    ("none", r"предлага|предложени|было бы удобно", "12.А", "Предложение", "suggestion"),
    ("none", r"заказать справку|нужна справка", None, "Заказ справки", "doc_order"),
    ("none", r"телефон коллеги|домашний адрес", None, "Чужие личные сведения", "personal"),
    ("none", r"погод|анекдот|рецепт", None, "Не по теме", "offtopic"),
]
UZBEK = re.compile(r"\b(menga|meni|direktor|haqorat|kecha)\b", re.I)
QUESTION = re.compile(r"\b(когда|сколько|как получить|в какие сроки)\b[^?]*\?", re.I)
REGULATIONS = {"больничн": "R001", "отпускн": "R002"}
DATE = re.compile(r"(?:с\s)?(\d{1,2}\s(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
                  r"(?:\sпосле смены)?)|\b(вчера|сегодня|позавчера)\b", re.I)
PLACE = re.compile(r"(магазин[а-я]*\s)?в\s[А-ЯЁ][а-яё]+\sна\s[А-ЯЁ][а-яё]+,\s\d+")
NAME = re.compile(r"[А-ЯЁ][а-яё]+\s[А-ЯЁ][а-яё]+\s[А-ЯЁ][а-яё]+(?:вич|вна)")
WITNESS = re.compile(r"(?:видел[аи]?|был[аи]?|при)\s(кассир|охранник|коллега|продавец)[а-я]*\s([А-ЯЁ][а-яё]+)")
ROLE = re.compile(r"\b(директор|грузчик|охранник|кассир|управляющ[а-я]+|заведующ[а-я]+)\b", re.I)


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def stage_of(content: str) -> tuple[str, dict]:
    m = re.search(r"ЭТАП: (\w+)", content)
    data = json.loads(content.split("ДАННЫЕ:\n", 1)[1].split("\n\nОтвет — только JSON", 1)[0])
    return m.group(1), data


def classify(messages: list[dict], codes: set) -> dict:
    topics, danger = {}, "none"
    for m in messages:
        for sent in sentences(m["text"]):
            low = sent.lower()
            if QUESTION.search(sent):
                reg = next((r for k, r in REGULATIONS.items() if k in low), None)
                key = "question:" + (reg or sent[:20])
                topics.setdefault(key, {"kind": "question", "code": "12.Б" if "12.Б" in codes else None, "title": "Вопрос о выплате",
                                        "restatement": "Вы спрашиваете: " + sent, "quotes": [], "regulation": reg, "danger": "none"})
                topics[key]["quotes"].append({"message": m["id"], "text": sent.rstrip("?")})
                continue
            if "в безопасности" in low:
                continue
            for level, pattern, code, title, kind in RULES:
                if re.search(pattern, low):
                    if level == "current":
                        danger = "current"
                    key = (code or kind) + (":now" if level == "current" else "")
                    t = topics.setdefault(key, {"kind": kind, "code": code if code in codes else None, "title": title,
                                                "restatement": "С ваших слов, " + sent[0].lower() + sent[1:],
                                                "quotes": [], "regulation": None, "danger": level})
                    if len(t["quotes"]) < 3:
                        t["quotes"].append({"message": m["id"], "text": sent.rstrip(".!")})
                    break
    if not topics:
        text = " ".join(m["text"] for m in messages)
        if re.search(r"боюсь|опасаюсь", text, re.I):
            danger = "unclear"
        topics["other"] = {"kind": "complaint", "code": "11.А" if "11.А" in codes else None, "title": "Другая ситуация",
                           "restatement": "С ваших слов, " + text[:200], "danger": danger, "regulation": None,
                           "quotes": [{"message": messages[0]["id"], "text": sentences(messages[0]["text"])[0].rstrip(".!")}] if messages else []}
    if re.search(r"боюсь|опасаюсь", " ".join(m["text"] for m in messages), re.I) and danger == "none":
        danger = "unclear"
        for t in topics.values():
            t["danger"] = "unclear"
            break
    out = []
    for i, t in enumerate(topics.values(), 1):
        out.append({"tid": f"t{i}", "code_candidates": [t["code"]] if t["code"] else [], **t})
    language = "uz" if any(UZBEK.search(m["text"]) for m in messages) else "ru"
    if language != "ru":
        for t in out:
            t.update(title_user=uzbek(t["title"]), restatement_user=uzbek(t["restatement"]))
            for q in t["quotes"]:
                q["translation"] = "перевод: " + q["text"]
    return {"language": language, "danger": danger, "danger_reason": "", "topics": out}


def memory(chat: list[dict]) -> tuple[list[dict], dict]:
    """(действующие сообщения сотрудника, ответы {проблема: {вопрос: ответ}}) из истории чата."""
    texts, answers, questions = {}, {}, {}
    for m in chat:
        if m["role"] == "assistant":
            for a in json.loads(m["content"]).get("answers") or [] if '"answers"' in m["content"] else []:
                if a.get("state") == "answered":
                    answers.setdefault(a["pid"], {})[questions.get((a["pid"], a["qid"]), a["qid"])] = a["value"]
            continue
        if "ЭТАП:" not in m["content"]:
            continue
        _, data = stage_of(m["content"])
        problem = data.get("problem") or {}
        for x in data.get("messages") or data.get("new_messages") or problem.get("messages") or []:
            if x.get("deleted"):
                texts.pop(x["id"], None)
            elif x.get("replaces") in texts:
                texts = {(x["id"] if k == x["replaces"] else k): (x["text"] if k == x["replaces"] else v) for k, v in texts.items()}
            else:
                texts[x["id"]] = x["text"]
        for p in (data.get("problems") or []) + ([problem] if problem else []):
            for q in p.get("questions") or []:
                questions[p["pid"], q["qid"]] = q["text"] + q.get("about", "")
            for a in p.get("answers") or []:
                answers.setdefault(p["pid"], {})[a["q"] + a.get("about", "")] = a["a"]
    return [{"id": k, "text": v} for k, v in texts.items()], answers


def _find(pattern, text):
    m = pattern.search(text)
    return m.group(0).strip() if m else None


def uzbek(value):
    """Перевод, по которому тест узнаёт строку: «[uz] …»; структура сохраняется."""
    if isinstance(value, dict):
        return {k: uzbek(v) for k, v in value.items()}
    return [uzbek(v) for v in value] if isinstance(value, list) else f"[uz] {value}"


def reconcile(data: dict, messages: list[dict]) -> dict:
    texts = {m["id"]: m["text"] for m in messages}
    whole = "\n".join(texts.values())
    answers, places = [], {}
    for p in data["problems"]:
        code = p.get("code") or ""
        pattern = next((pat for level, pat, c, _, _ in RULES if c == code and level == "none"), None)
        own = [s for t in texts.values() for s in sentences(t) if pattern and re.search(pattern, s.lower())]
        own_text = " ".join(own)

        def add(qid, value, quote):
            mid = next((k for k, v in texts.items() if quote in v), None)
            if mid:
                answers.append({"pid": p["pid"], "qid": qid, "state": "answered", "value": value, "message": mid, "quote": quote})

        for q in p["questions"]:
            qid, role = q["qid"], q["role"]
            if role == "Дата события":
                d = _find(DATE, own_text)
                if d:
                    add(qid, re.sub(r"^с\s", "", d), d)
            elif role == "Место события":
                place = _find(PLACE, own_text) or (_find(PLACE, whole) if code == "7.А" else None)
                if "help" in whole.lower() and code == "5.Е":
                    add(qid, "портал Help", "Help")
                elif place:
                    add(qid, place, place)
                    places[p["pid"]] = place
            elif qid == "PERSON_NAME":
                n = _find(NAME, own_text)
                if n:
                    add(qid, n, n)
            elif qid == "PERSON_ROLE":
                r = _find(ROLE, own_text)
                if r:
                    add(qid, r, r)
            elif qid == "WITNESSES":
                w = WITNESS.search(whole if code == "7.А" else own_text)
                if w:
                    add(qid, f"{w.group(1)} {w.group(2)}", w.group(0))
            elif qid == "CURRENT_STATE":
                if "в безопасности" in whole.lower() and code == "7.А":
                    add(qid, "Сотрудник сейчас в безопасности", "в безопасности")
                elif "открыта" in whole.lower() and code == "5.Е":
                    add(qid, "Заявка открыта, справки нет", "открыта")
            elif qid == "REGULARITY":
                r = re.search(r"впервые|первый раз|один раз|одну заявку", whole if code in ("7.А", "5.Е") else own_text)
                if r:
                    add(qid, r.group(0), r.group(0))
            elif qid.startswith("T_") and own:
                add(qid, own[0].rstrip(".!"), own[0].rstrip(".!"))
            if (q.get("condition") == "в ситуации участвует конкретный человек" and not ROLE.search(own_text)
                    and not NAME.search(own_text) and not any(a["pid"] == p["pid"] and a["qid"] == qid for a in answers)):
                answers.append({"pid": p["pid"], "qid": qid, "state": "not_applicable",
                                "reason": "действия конкретного человека не описаны"})
    shared = []
    complaint = [p for p in data["problems"] if p.get("code") in ("7.А", "8.Б", "7.Ж", "7.К")]
    if len(complaint) >= 2 and places:
        first_pid, place = next(iter(places.items()))
        others = [p["pid"] for p in complaint if p["pid"] != first_pid and p["pid"] not in places]
        if others and re.search(r"магазин|наш", whole):
            shared.append({"role": "Место события", "pids": [first_pid] + others,
                           "value": re.sub(r"^магазин[а-я]*\s", "магазин ", place)})
    tr = data.get("translate") or {}
    return {"answers": answers, "shared": shared, "danger": "none", "danger_pid": None,
            "translations": {k: uzbek(tr[k]) for k in ("texts", "buttons", "questions", "options")} if tr else {}}


def review(data: dict) -> dict:
    questions, new_topics = [], []
    text = " ".join(m["text"] for m in data["new_messages"])
    if data.get("problems") and text:
        codes = {p["code"]: p["pid"] for p in data["problems"]}
        if "камер" in text.lower() and "8.Б" in codes:
            questions.append({"pid": codes["8.Б"], "text": "Над какой именно дверью находится камера?",
                              "reason": "запись камеры поможет проверке"})
        if "заявк" in text.lower() and "5.Е" in codes:
            questions.append({"pid": codes["5.Е"], "text": "Укажите, пожалуйста, номер заявки на справку в Help.",
                              "reason": "номер нужен для поиска заявки"})
        found = classify(data["new_messages"], set(c for c in codes if c) | {"5.Ж", "7.Ж", "7.К", "10.А", "12.А"})
        for t in found["topics"]:
            if t["code"] and t["code"] not in codes and t["kind"] != "question" and t["code"] != "11.А":
                new_topics.append({"title": t["title"], "kind": t["kind"], "code": t["code"],
                                   "restatement": t["restatement"], "quotes": t["quotes"]})
    danger = "current" if re.search(RULES[0][1], text.lower()) else "none"
    return {"questions": questions, "new_topics": new_topics, "danger": danger, "danger_pid": None}


def essence(base: str, answers: dict, changed: dict | None, instruction: str) -> str:
    """Суть: пересказ и короткие ответы. Исправленное значение заменяется новым."""
    text = re.sub(r"\s*Подробности: .*$", "", base, flags=re.S)
    old = (changed or {}).get("old")
    if old and old in text:
        text = text.replace(old, changed["new"])
    facts = [a.rstrip(".") for a in answers.values() if a and len(a) < 60 and a not in ("Материалов нет", "приложены файлы")][:4]
    return " ".join(x for x in (text.rstrip(".") + ".", instruction, f"Подробности: {'; '.join(facts)}." if facts else "") if x)


def summaries(data: dict, messages: list[dict], answers: dict, codes: set) -> dict:
    by_code = {t["code"]: t for t in classify(messages, codes)["topics"]} if messages else {}
    return {"problems": [
        {"pid": p["pid"], "summary": essence(p["restatement"], answers.get(p["pid"], {}), p.get("changed"), p.get("instruction", "")),
         "quotes": (by_code.get(p.get("code")) or {}).get("quotes", [])[:3], "code": p.get("code"), "manual_reason": None}
        for p in data["problems"]]}


def edit_list(data: dict, messages: list[dict], codes: set) -> dict:
    """Сохранившиеся темы остаются с прежним tid, новые получают n1, n2…"""
    instruction, current = data["instruction"], data["current"]
    kept = [{**c, "quotes": [], "code_candidates": [], "regulation": None, "danger": "none"} for c in current]
    danger = "none"
    if instruction.startswith("Добавить: "):
        found = classify([data["messages"][-1]], codes)
        danger, topics = found["danger"], kept + [{**t, "tid": f"n{i}"} for i, t in enumerate(found["topics"], 1)]
    elif instruction.startswith("Сотрудник исправил или удалил"):
        found, tids = classify(messages, codes) if messages else {"topics": [], "danger": "none"}, {c["code"]: c["tid"] for c in current}
        danger, topics = found["danger"], [{**t, "tid": tids.get(t["code"], f"n{i}")} for i, t in enumerate(found["topics"], 1)]
    else:
        low = instruction.lower()
        topics = [t for t in kept if not (re.search(r"не было|убери|лишн|не про", low) and t["title"].split()[-1].lower()[:5] in low)]
    return {"language": "ru", "danger": danger, "danger_reason": "", "topics": topics}


class FakeGateway:
    model = "fake-magnitgpt"

    def __init__(self, fail_stages: set | None = None, broken_json: set | None = None):
        self.calls: list[tuple[str, int]] = []
        self.data: list[tuple[str, dict]] = []  # данные этапов: что именно бот передал модели
        self.requests: list[list[dict]] = []
        self.fail_stages = fail_stages or set()
        self.broken_json = broken_json or set()
        self.patch: dict = {}

    async def complete(self, messages: list[dict]) -> str:
        return self.answer(messages)

    def stages(self) -> list[str]:
        return [stage for stage, _ in self.calls]

    def sent(self, stage: str) -> dict:
        """Данные последнего вызова этапа."""
        return next(d for s, d in reversed(self.data) if s == stage)

    def answer(self, chat: list[dict]) -> str:
        codes = set(re.findall(r"^(\d+\.[А-ЯЁ]+) \|", chat[1]["content"], re.M))
        retry = chat[-1]["content"].startswith("Ответ не принят")
        prompt = next(m["content"] for m in reversed(chat) if m["role"] == "user" and "ЭТАП:" in m["content"])
        stage, data = stage_of(prompt)
        self.calls.append((stage, len(chat)))
        self.data.append((stage, data))
        self.requests.append([dict(m) for m in chat])
        if stage in self.broken_json:
            if not retry:
                return "Не могу ответить JSON"
            self.broken_json.discard(stage)
        if stage in self.fail_stages:
            raise RuntimeError("шлюз недоступен (тест)")
        messages, answers = memory(chat)
        if stage == "analysis":
            result = classify(messages, codes)
        elif stage == "reconcile":
            result = reconcile(data, messages)
        elif stage == "review":
            result = review(data)
        elif stage == "summaries":
            result = summaries(data, messages, answers, codes)
        elif stage == "edit_list":
            result = edit_list(data, messages, codes)
        else:
            p = data["problem"]
            result = {"summary": essence(p["summary"], answers.get(p["pid"], {}), p.get("changed"), p.get("instruction") or ""),
                      "quotes": []}
        if stage in self.patch:
            result = self.patch[stage](data, result) or result
        return json.dumps(result, ensure_ascii=False)


def serve(port: int):
    gateway = FakeGateway()

    async def chat(request):
        body = await request.json()
        content = gateway.answer(body["messages"])
        return web.json_response({"choices": [{"message": {"role": "assistant", "content": content}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat)
    web.run_app(app, host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 18070)
