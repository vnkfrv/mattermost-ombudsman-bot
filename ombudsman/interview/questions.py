"""Сверка с вопросниками, общие факты, основные вопросы, свободное дополнение и уточнения ИИ (V3/02 §1–2)."""

import re

from .. import catalog as catalog_mod
from .. import db, settings, texts
from ..ai import prompts, validate
from . import language, store
from .util import is_refusal, is_unknown, looks_like_date, normalize_phone, parse_date, parse_number, similar

T = texts.t
EPISODE_ROLES = ("Дата события", "Место события", "Свидетели")
SAME = {"Дата события": "SAME_DATE_CHECK", "Место события": "SAME_PLACE_CHECK", "Участник": "SAME_PERSON_CHECK"}
FALLBACK_QUESTIONS = [
    ("Когда это произошло?", "Дата", "Дата события"),
    ("Где это произошло?", "Текст", "Место события"),
    ("Есть ли у вас подтверждающие материалы? Прикрепите файл или нажмите «Материалов нет».", "Файл или текст", "Материалы"),
]
# Анкету заявителя бот собирает сам: такие «уточнения» ИИ в очередь не попадают (02 §2).
ABOUT_APPLICANT = re.compile(r"\bва(?:ш|ша|ше|ши|шу|шего|шей)\b[^?]{0,30}\b(?:фио|фамили|имя|имени|телефон|номер телефона|должност|мест\w+ работы|"
                             r"подразделени)|\bкак вас зовут|\bкем вы работаете|\bгде вы работаете", re.I)
NOTHING = re.compile(r"^\W*(?:нет|нету|материалов нет|нет материалов|ничего нет|никаких)\W*$", re.I)


def question_key(inst: dict) -> str:
    """ID вопроса для модели: вопрос каталога и область — участник a1 или эпизод e1."""
    return (inst["question_ext_id"] or f"F{inst['position']}") + (f"@{inst['scope_key']}" if inst["scope_key"] else "")


def asks_for_file(inst: dict) -> bool:
    return inst["semantic_role"] == "Материалы" or inst["answer_format"] == "Файл или текст"


class Questions:
    # ------------------------------------------------------------------ проблемы в работе

    async def _live_problems(self, ctx) -> list[dict]:
        return [p for p in await store.problems(ctx.d["appeal"])
                if p["status"] in ("draft", "confirmed") and p["final_order"] is None]

    async def _number(self, ctx, pid) -> int:
        """Номер, который видит сотрудник, — тот же, что будет при регистрации: после закреплённых
        экстренных, без отменённых (03 §2)."""
        order = [str(p["id"]) for p in await self._live_problems(ctx)]
        return await self._registered_count(ctx) + order.index(str(pid)) + 1

    def _tid(self, ctx, pid) -> str:
        return next(t for t, p in ctx.d["pids"].items() if p == str(pid))

    async def _start_questions(self, ctx, only: list | None = None):
        """Очередь основных вопросов по снимку каталога. only — проблемы, добавленные по ходу опроса."""
        types = (await self._snapshot(ctx))["types"]
        problems = await self._live_problems(ctx)
        targets = [p for p in problems if p["kind"] != "question" and (only is None or str(p["id"]) in only)]
        if all(p["kind"] == "question" for p in problems):
            await self._file_scopes(ctx)  # опрашивать не о чем: разобрать файлы и зарегистрировать
            return
        for p in targets:
            typ = types.get((p["classifier_snapshot"] or {}).get("code") or "")
            questions = typ["questions"] if typ else [
                {"qid": None, "text": text, "format": fmt, "role": role, "allow_unknown": role != "Материалы", "options": [],
                 "condition": "always", "position": i} for i, (text, fmt, role) in enumerate(FALLBACK_QUESTIONS, 1)
            ] if p["kind"] == "complaint" else []
            people = await db.pool().fetch("SELECT id, key FROM persons WHERE problem_id = $1 ORDER BY key", p["id"])
            episodes = await db.pool().fetch("SELECT id, key FROM episodes WHERE problem_id = $1 ORDER BY key", p["id"])
            for q in questions:
                scopes = [(None, None, "")]
                if q["role"] == "Участник" and people:
                    scopes = [(x["id"], None, x["key"]) for x in people]
                elif q["role"] in EPISODE_ROLES and episodes:
                    scopes = [(None, x["id"], x["key"]) for x in episodes]
                for person, episode, scope in scopes:
                    await db.pool().execute(
                        "INSERT INTO question_instances(problem_id, question_ext_id, origin, prompt_snapshot, answer_format, "
                        "semantic_role, allow_unknown, answer_options, condition_code, position, person_id, episode_id, scope_key) "
                        "VALUES ($1,$2,'base',$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) ON CONFLICT DO NOTHING",
                        p["id"], q["qid"], q["text"], q["format"], q["role"], q["allow_unknown"], q.get("options") or [],
                        q.get("condition", "always"), q["position"], person, episode, scope)
        has_questions = any([await store.instances(p["id"], "base") for p in targets])
        ctx.d["shared_queue"] = []
        if has_questions or ctx.s["language"] != language.RU:
            await self._reconcile(ctx, targets)
        else:
            await self._build_queue(ctx)

    # ------------------------------------------------------------------ сверка (вызов 2)

    async def _reconcile(self, ctx, problems: list[dict]):
        known = await self._messages(ctx)
        payload, allowed, by_key, everything = [], {}, {}, []
        for p in problems:
            tid, insts = self._tid(ctx, p["id"]), await store.instances(p["id"], "base")
            everything += insts
            allowed[tid] = {question_key(i) for i in insts}
            by_key.update({(tid, question_key(i)): i for i in insts})
            payload.append({"pid": tid, "code": (p["classifier_snapshot"] or {}).get("code"), "title": p["title"],
                            "restatement": p["restatement"], "questions": [
                                {"qid": question_key(i), "text": i["prompt_snapshot"], "format": i["answer_format"],
                                 "role": i["semantic_role"],
                                 "condition": catalog_mod.CONDITION_TEXT.get(i["condition_code"], "всегда"),
                                 **({"about": i["about"]} if i["about"] else {})} for i in insts]})
        translate = language.request(ctx.s["language"], everything, with_texts=not ctx.d.get("tr"))
        result = await self._ai(ctx, "reconcile", prompts.reconcile(payload, known.new, translate),
                                lambda c, final: validate.reconcile(c, allowed, known.texts, final))
        if result is None:
            for p in problems:
                await store.add_reason(p["id"], "сбой сверки ИИ")
            await self._next_shared(ctx)
            return
        if translate:
            await self._store_translation(ctx, language.clean(translate, result["translations"]), everything)
        found = 0
        for a in result["answers"]:
            inst = await store.instance(by_key[a["pid"], a["qid"]]["id"])
            if inst["state"] != "missing":
                continue
            if a["state"] == "answered":
                await self._store_answer(ctx, inst, "answered", a["value"], "description", known.ids[a["message"]], a["quote"],
                                         known.times[a["message"]])
                ctx.d.setdefault("told", {})[str(inst["id"])] = a["value"]
                found += 1
            elif inst["condition_code"] != "always":  # безусловный вопрос неприменимым не бывает (T15)
                await db.pool().execute("UPDATE question_instances SET state = 'not_applicable', reason = $2 WHERE id = $1",
                                        inst["id"], a["reason"])
        ctx.note(f"Сверка: найдено ответов {found}, общих фактов {len(result['shared'])}")
        ctx.d["shared_queue"] = [{"role": s["role"], "pids": [ctx.d["pids"][t] for t in s["pids"]], "value": s["value"]}
                                 for s in result["shared"]]
        if not await self._late_danger(ctx, result, [], "shared"):
            await self._next_shared(ctx)

    async def _store_translation(self, ctx, tr: dict, instances: list[dict]):
        if not ctx.d.get("tr"):
            ctx.d["tr"] = {"texts": tr["texts"], "buttons": tr["buttons"]}
        for inst in instances:
            qid = inst["question_ext_id"] or f"F{inst['position']}"
            await db.pool().execute("UPDATE question_instances SET prompt_user = $2, options_user = $3 WHERE id = $1", inst["id"],
                                    tr["questions"].get(qid, ""), tr["options"].get(qid, []))

    async def _late_danger(self, ctx, result: dict, new_topics: list, resume: str) -> bool:
        """Угроза, найденная после первичного разбора (вызовы 2 и 4): экстренный путь только для своей проблемы."""
        if result["danger"] == "none" or (result["danger"] == "unclear" and ctx.d.get("danger_checked")):
            return False
        complaints = [t["tid"] for t in self._main_topics(ctx) if t["kind"] == "complaint"]
        tid = result["danger_pid"] or (complaints[0] if len(complaints) == 1 and not new_topics else None)
        if tid is None and new_topics:
            topic = new_topics.pop(0)
            ctx.d["topics"].append(topic)
            tid = topic["tid"]
        await (self._alarm if result["danger"] == "current" else self._check_danger)(ctx, [tid] if tid else [], resume)
        return True

    # ------------------------------------------------------------------ общие факты (решение 3.3)

    async def _shared_groups(self, ctx, item: dict) -> list[list[dict]]:
        """Одинаковые вопросы названных проблем. У проблемы с несколькими эпизодами общей даты нет."""
        live, groups = {str(p["id"]) for p in await self._live_problems(ctx)}, {}
        for pid in item["pids"]:
            if pid not in live:
                continue
            own = [i for i in await store.instances(pid, "base") if i["semantic_role"] == item["role"] and not i["scope_key"]]
            for inst in own if item["role"] == "Участник" else own[:1]:
                groups.setdefault(inst["question_ext_id"] if item["role"] == "Участник" else "", []).append(inst)
        return [g for g in groups.values() if len(g) > 1 and any(i["state"] == "missing" for i in g)
                and len({validate.norm(i["value"]) for i in g if i["state"] == "answered"}) < 2]

    async def _next_shared(self, ctx):
        queue = ctx.d.get("shared_queue") or []
        while queue:
            item = queue[0]
            groups = await self._shared_groups(ctx, item)
            if not groups:
                queue.pop(0)  # факт известен у всех или общего вопроса нет
                continue
            item["value"] = next((i["value"] for g in groups for i in g if i["state"] == "answered"), item["value"])
            pids = {str(i["problem_id"]) for g in groups for i in g}
            numbers = [str(await self._number(ctx, p)) for p in item["pids"] if p in pids]
            joined = f"{', '.join(numbers[:-1])} и {numbers[-1]}" if ctx.s["language"] == language.RU else ", ".join(numbers)
            events = ctx.t("SHARED_EVENTS_IN" if item["role"] == "Участник" else "SHARED_EVENTS", numbers=joined)
            text = ctx.t(SAME[item["role"]], events=events, date=item["value"], place=item["value"], person=item["value"])
            if not item["value"]:
                text = re.sub(r"\s*[—–-]\s*(?=\?|$)", "", text)  # само значение ещё не названо (A3-04)
            await ctx.say(text, ctx.keys(SAME[item["role"]], "shared"))
            ctx.go("SHARED_FACTS")
            return
        await self._build_queue(ctx)

    async def b_shared(self, ctx, v: str):
        item = ctx.d["shared_queue"].pop(0)
        if v == "0":
            for group in await self._shared_groups(ctx, item):
                gid = f"{item['role']}:{group[0]['id']}"
                for inst in group:
                    await db.pool().execute("UPDATE question_instances SET shared_group = $2 WHERE id = $1", inst["id"], gid)
                source = next((i for i in group if i["state"] == "answered"), None)
                if source:
                    await self._store_answer(ctx, {**source, "shared_group": gid}, "answered", source["value"], "shared_fact",
                                             source["source_message_id"], source["source_quote"])
                elif item["value"] and item["role"] != "Участник":
                    await self._store_answer(ctx, {**group[0], "shared_group": gid}, "answered", item["value"], "shared_fact")
            ctx.note(f"Общий факт подтверждён: {item['role']} — {item['value'] or 'значение спросим один раз'}")
        await self._next_shared(ctx)

    async def m_SHARED_FACTS(self, ctx):
        """Текст там, где нужен выбор: сохранить и повторить кнопки отдельным сообщением."""
        await self._mark(ctx, "addition")
        await ctx.repeat(ctx.t("CHECK_DANGER_REPEAT"))

    m_NEW_TOPIC_CONFIRM = m_FILE_SCOPE = m_CANCEL_ONLY = m_SHARED_FACTS

    async def _store_answer(self, ctx, inst: dict, state: str, value: str, source: str, message_id=None, quote: str = "",
                            said_at=None) -> list[str]:
        """Новая версия ответа; подтверждённый общий факт меняется у всех неотправленных проблем группы (02 §2).
        Возвращает проблемы, которых коснулся ответ."""
        normalized = None
        if state == "answered" and (inst["semantic_role"] == "Дата события" or inst["answer_format"] == "Дата"):
            tz, tz_source = await self._tz(ctx)
            normalized = parse_date(value, await self._local(ctx, said_at or store.now()), tz, tz_source)
        targets = [inst["id"]]
        if inst["shared_group"]:
            targets = [r["id"] for r in await db.pool().fetch(
                "SELECT q.id FROM question_instances q JOIN problems p ON p.id = q.problem_id WHERE q.shared_group = $1 "
                "AND p.final_order IS NULL ORDER BY p.position", inst["shared_group"])]
        for iid in targets:
            await store.set_answer(iid, state, value, source, message_id, quote, normalized)
        return [str(r["problem_id"]) for r in await db.pool().fetch(
            "SELECT DISTINCT problem_id FROM question_instances WHERE id = ANY($1)", targets)]

    # ------------------------------------------------------------------ основные вопросы (без ИИ)

    async def _missing(self, ctx) -> list[str]:
        return [str(i["id"]) for p in await self._live_problems(ctx) for i in await store.instances(p["id"], "base")
                if i["state"] == "missing"]

    async def _build_queue(self, ctx):
        ctx.d["queue"] = await self._missing(ctx)
        ctx.d.setdefault("asked", {})
        await self._ask_next(ctx)

    async def _pop_answered(self, ctx, queue: list) -> dict | None:
        """Первый вопрос очереди, на который ещё нет ответа, у проблемы, которая ещё оформляется."""
        live = {str(p["id"]) for p in await self._live_problems(ctx)}
        while queue:
            inst = await store.instance(queue[0])
            if inst["state"] == "missing" and str(inst["problem_id"]) in live:
                return inst
            queue.pop(0)
        return None

    async def _ask_next(self, ctx):
        inst = await self._pop_answered(ctx, ctx.d["queue"])
        if inst:
            await self._ask(ctx, inst)
            ctx.go("STANDARD_QUESTIONS")
            return
        after = ctx.d.pop("after_base", None)
        if after == "summaries":
            await self._summaries(ctx)
        elif after == "recard":
            text = ctx.d.pop("recard_text", "")
            await self._recard(ctx, ctx.d.pop("recard_pids"), changed={"q": "сообщение сотрудника", "old": "", "new": text or "удалено"})
        elif ctx.d.get("reviewed"):
            await self._ask_extra(ctx)
        else:
            await ctx.say(ctx.t("FREE_ADDITION") + "\n\n" + ctx.t("FREE_HINT"),
                          [ctx.key(ctx.buttons("FREE_ADDITION")[0], "no_addition")])
            ctx.go("FREE_ADDITION")

    async def _ask(self, ctx, inst: dict):
        pid = str(inst["problem_id"])
        n, problem = await self._number(ctx, pid), await store.problem(pid)
        title = ctx.own(problem, "title")
        if inst["origin"] == "ai":
            total = ctx.d["extra_total"]
            progress = ctx.t("EXTRA_PROGRESS", i=total - len(ctx.d["extra_queue"]) + 1, total=total)
            head = f"{ctx.t('PROBLEM_LABEL', n=n, title=title)}\n{progress}"
        else:
            asked = ctx.d["asked"].get(pid, 0)
            remaining = sum(1 for i in await store.instances(pid, "base") if i["state"] == "missing")
            progress = ctx.t("PROGRESS", i=asked + 1, total=asked + remaining)
            head = f"{ctx.t('PROBLEM_LABEL', n=n, title=title)} · {progress}" if asked \
                else f"{ctx.t('PROBLEM_START', n=n, title=title)}\n{progress}"
        if inst["about"]:
            head += "\n" + ctx.t("ABOUT_PERSON" if inst["person_id"] else "ABOUT_EPISODE", label=inst["about"])
        hint, keys = await self._hint(ctx, inst)
        await ctx.say("\n\n".join(x for x in (head, inst["prompt_user"] or inst["prompt_snapshot"], hint) if x), keys)
        ctx.d.update(current=str(inst["id"]), format_retry=False)
        await db.pool().execute("UPDATE question_instances SET asked_at = now() WHERE id = $1", inst["id"])

    async def _hint(self, ctx, inst: dict) -> tuple[str, list]:
        """Подсказка и кнопки по формату и роли вопроса (06, «Список, вопросы и карточки»)."""
        role, fmt = inst["semantic_role"], inst["answer_format"]
        unknown = [ctx.key(ctx.t("UNKNOWN_DEFAULT"), "answer", "unknown")] if inst["allow_unknown"] else []
        if asks_for_file(inst):
            return ctx.t("FILE_HINT"), [ctx.key(ctx.buttons("FILE_HINT")[0], "answer", "nofiles")]
        if fmt == "Выбор из списка":
            return ctx.t("CHOICE_HINT"), [ctx.key(o[:60], "answer", f"opt:{k}") for k, o in
                                          enumerate(inst["options_user"] or inst["answer_options"])] + unknown
        if fmt == "Да или нет":
            yes, no = ctx.buttons("YES_NO_HINT")[:2]
            return ctx.t("YES_NO_HINT"), [ctx.key(yes, "answer", "yes"), ctx.key(no, "answer", "no")] + unknown
        if role in ("Дата события", "Место события") or fmt == "Дата":
            prior = ctx.d["prior"] = await self._prior_values(ctx, inst)
            if prior:
                return ctx.t("PLACE_HINT" if role == "Место события" else "DATE_HINT"), \
                    [ctx.key(v[:60], "answer", f"prior:{k}") for k, v in enumerate(prior)] + unknown
        return (ctx.t("TEXT_HINT") if unknown else ""), unknown

    async def _prior_values(self, ctx, inst: dict) -> list[str]:
        """Ранее названные в обращении даты или места — кнопками, без подстановки (T10, T11)."""
        rows = await db.pool().fetch(
            "SELECT qi.value FROM question_instances qi JOIN problems p ON p.id = qi.problem_id "
            "WHERE p.appeal_id = $1 AND qi.semantic_role = $2 AND qi.state = 'answered' AND qi.id <> $3 AND qi.value <> '' "
            "GROUP BY qi.value ORDER BY min(qi.answered_at)", ctx.d["appeal"], inst["semantic_role"], inst["id"])
        return [r["value"] for r in rows][:4]

    async def _typed(self, ctx, inst: dict) -> tuple[str, str] | None:
        """Локальная проверка набранного ответа: (состояние, значение). None — бот попросил написать иначе."""
        fmt, text = inst["answer_format"], ctx.text
        if is_refusal(text):
            return "refused", ""
        if is_unknown(text):
            return "unknown", ""
        if fmt == "Выбор из списка":
            for options in (inst["answer_options"], inst["options_user"]):
                for k, option in enumerate(options):
                    if validate.norm(option) == validate.norm(text):
                        return "answered", inst["answer_options"][k]
            await ctx.repeat(ctx.t("CHECK_DANGER_REPEAT"))
            return None
        if fmt == "Телефон":
            phone = normalize_phone(text)
            if not phone:
                await ctx.say(ctx.t("INVALID_PHONE"), service=True)
                return None
            return "answered", phone
        bad = "INVALID_DATE" if (fmt == "Дата" or inst["semantic_role"] == "Дата события") and not looks_like_date(text) else \
            "INVALID_NUMBER" if fmt in ("Число", "Сумма") and parse_number(text) is None else ""
        if bad and not ctx.d.get("format_retry"):
            ctx.d["format_retry"] = True  # второй раз ответ принимается как есть: сотрудник не застревает
            await ctx.say(ctx.t(bad), service=True)
            return None
        return "answered", text

    async def _read_answer(self, ctx, inst: dict, purpose: str) -> tuple[str, str] | None:
        """Ответ из текста и файлов сообщения. None — ответа пока нет."""
        files = await self._mark(ctx, purpose, problem_id=inst["problem_id"])
        wants_file = asks_for_file(inst)
        if files:
            ctx.note("Файлы привязаны к проблеме: " + ", ".join(f["name"] for f in files))
            if not wants_file:
                await self._close_materials(ctx, inst["problem_id"])
        if wants_file or (inst["origin"] == "ai" and files):
            if ctx.text and not files and NOTHING.match(ctx.text) and wants_file:
                return "answered", texts.buttons("FILE_HINT")[0]
            if ctx.text and not files and is_refusal(ctx.text):
                return "refused", ""
            return ("answered", ctx.text or T("VALUE_FILES")) if ctx.text or files else None
        if not ctx.text:
            if files:
                await ctx.repeat()  # файл принят, но на сам вопрос ответа ещё нет
            return None
        return await self._typed(ctx, inst)

    async def _close_materials(self, ctx, pid):
        """Файл пришёл раньше вопроса о материалах — вопрос закрыт (T76)."""
        for inst in await store.instances(pid, "base"):
            if inst["semantic_role"] == "Материалы" and inst["state"] == "missing":
                await self._store_answer(ctx, inst, "answered", T("VALUE_FILES"), "file", ctx.msg_id)

    async def m_STANDARD_QUESTIONS(self, ctx):
        inst = await store.instance(ctx.d["current"])
        answer = await self._read_answer(ctx, inst, "answer" if inst["origin"] == "base" else "clarification")
        if answer:
            await self._store_answer(ctx, inst, *answer, "answer", ctx.msg_id, ctx.text)
            await self._after_answer(ctx, inst)

    m_ADDITIONAL_QUESTIONS = m_STANDARD_QUESTIONS

    def _button_value(self, ctx, inst: dict, v: str) -> tuple[str, str]:
        """(состояние, значение) кнопки вопроса. Значение хранится по-русски, как в каталоге."""
        kind, _, index = v.partition(":")
        if kind == "unknown":
            return "unknown", ""
        if kind in ("yes", "no"):
            return "answered", texts.buttons("YES_NO_HINT")[kind == "no"]
        return "answered", texts.buttons("FILE_HINT")[0] if kind == "nofiles" else \
            (ctx.d["prior"] if kind == "prior" else inst["answer_options"])[int(index)]

    async def b_answer(self, ctx, v: str):
        inst = await store.instance(ctx.d["current"])
        await self._store_answer(ctx, inst, *self._button_value(ctx, inst, v), "button")
        await self._after_answer(ctx, inst)

    async def _after_answer(self, ctx, inst: dict):
        if inst["origin"] == "ai":
            await self._ask_extra(ctx)
            return
        pid = str(inst["problem_id"])
        ctx.d["asked"][pid] = ctx.d["asked"].get(pid, 0) + 1
        await self._ask_next(ctx)

    # ------------------------------------------------------------------ дополнение и уточнения (вызов 4)

    async def m_FREE_ADDITION(self, ctx):
        await self._mark(ctx, "addition")
        await self._review(ctx)

    async def b_no_addition(self, ctx, v: str):
        await self._review(ctx)

    async def _review(self, ctx):
        rounds = int(settings.get("max_additional_question_rounds") or 0)
        ctx.d["reviewed"] = True
        if ctx.s["round_no"] >= rounds:
            await self._to_summaries(ctx, exhausted=rounds > 0)
            return
        ctx.s["round_no"] += 1
        codes, _ = await self._codes(ctx)
        known = await self._messages(ctx)
        payload, asked = [], {}
        for p in await self._live_problems(ctx):
            tid = self._tid(ctx, p["id"])
            insts = asked[tid] = await store.instances(p["id"])
            payload.append({"pid": tid, "code": (p["classifier_snapshot"] or {}).get("code"), "title": p["title"],
                            "answers": self._untold(ctx, insts)})
        result = await self._ai(ctx, "review", prompts.review(ctx.s["round_no"], rounds, payload, known.new),
                                lambda c, final: validate.review(c, set(asked), codes, known.texts, final))
        if result is None:
            for p in await self._live_problems(ctx):
                await store.add_reason(p["id"], "сбой проверки ИИ")
            await self._to_summaries(ctx)
            return
        for c in result["contradictions"]:
            await store.add_reason(ctx.d["pids"][c["pid"]], "противоречие: " + c["text"][:150])
        questions = []
        for q in result["questions"]:
            prompts_known = [i["prompt_snapshot"] for i in asked[q["pid"]]] + [x["text"] for x in questions if x["pid"] == q["pid"]]
            if ABOUT_APPLICANT.search(q["text"]) or any(similar(q["text"], old) for old in prompts_known):
                ctx.note(f"Уточнение отброшено, уже спрашивали или это анкета: {q['text']}")
                continue
            questions.append(q)
        await db.pool().execute(  # повтор прерванной проверки не удваивает вопросы раунда
            "DELETE FROM question_instances q USING problems p WHERE p.id = q.problem_id AND p.appeal_id = $1 "
            "AND q.origin = 'ai' AND q.round_no = $2 AND q.state = 'missing'", ctx.d["appeal"], ctx.s["round_no"])
        ctx.d["extra_queue"] = [str(await db.pool().fetchval(
            "INSERT INTO question_instances(problem_id, origin, prompt_snapshot, prompt_user, position, round_no, reason) "
            "SELECT $1::uuid, 'ai', $2, $3, COALESCE(MAX(position), 0) + 1, $4, $5 FROM question_instances "
            "WHERE problem_id = $1::uuid AND origin = 'ai' RETURNING id", ctx.d["pids"][q["pid"]], q["text"],
            q["text_user"] if ctx.s["language"] != language.RU else "", ctx.s["round_no"], q["reason"])) for q in questions]
        ctx.d["extra_total"] = len(ctx.d["extra_queue"])
        ctx.d["round_work"] = bool(ctx.d["extra_queue"])
        topics = []
        for t in result["new_topics"]:
            t.update(tid=self._next_tid(ctx), regulation=None, danger="none", code_candidates=[])
            self._bind_quotes(t, known)
            topics.append(t)
        ctx.note(f"Проверка, раунд {ctx.s['round_no']}: уточнений {len(questions)}, новых тем {len(topics)}")
        ctx.d.update(new_topics=topics, added=[])
        if not await self._late_danger(ctx, result, topics, "topics"):
            await self._next_new_topic(ctx)

    def _untold(self, ctx, insts: list[dict]) -> list[dict]:
        """Ответы, которых модель ещё не видела: каждый вызов добавляет только новое (A3-03)."""
        told, out = ctx.d.setdefault("told", {}), []
        for i in insts:
            now = i["value"] or i["state"]
            if i["state"] != "missing" and told.get(str(i["id"])) != now:
                told[str(i["id"])] = now
                out.append({"q": i["prompt_snapshot"], "state": i["state"], "a": i["value"],
                            **({"about": i["about"]} if i["about"] else {})})
        return out

    async def _next_new_topic(self, ctx):
        topics = ctx.d["new_topics"]
        if topics:
            await ctx.say(ctx.t("NEW_TOPIC_FOUND", title=ctx.own(topics[0], "title")), ctx.keys("NEW_TOPIC_FOUND", "new_topic"))
            ctx.go("NEW_TOPIC_CONFIRM")
            return
        added = ctx.d.get("added")
        if added:
            # Новая проблема проходит свои основные вопросы, затем ещё одна проверка в счёт раундов (A3-25).
            ctx.d.update(added=[], round_work=True)
            await self._start_questions(ctx, only=added)
            return
        await self._ask_extra(ctx)

    async def b_new_topic(self, ctx, v: str):
        topic = ctx.d["new_topics"].pop(0)
        if v == "0":
            ctx.d["topics"].append(topic)
            await self._create_problems(ctx)
            ctx.d["added"].append(ctx.d["pids"][topic["tid"]])
        await self._next_new_topic(ctx)

    async def _ask_extra(self, ctx):
        inst = await self._pop_answered(ctx, ctx.d.get("extra_queue") or [])
        if inst:
            await self._ask(ctx, inst)
            ctx.go("ADDITIONAL_QUESTIONS")
        elif ctx.d.pop("round_work", False):
            await self._review(ctx)
        else:
            await self._to_summaries(ctx)

    async def _to_summaries(self, ctx, exhausted: bool = False):
        """К карточкам. Незаданный основной вопрос сначала задаётся, пробелы после последнего раунда отмечаются (T17)."""
        gaps = []
        for p in await self._live_problems(ctx) if exhausted else []:
            holes = [i for i in await store.instances(p["id"]) if i["state"] in ("unknown", "refused")]
            if holes:
                await store.add_reason(p["id"], "есть неуточнённые пункты")
                gaps += [(i["prompt_user"] or i["prompt_snapshot"]).rstrip(" ?.") for i in holes]
        if gaps:
            await ctx.say(ctx.t("MANUAL_REVIEW", gaps="; ".join(dict.fromkeys(gaps))), service=True)
        if await self._missing(ctx):
            ctx.d["after_base"] = "summaries"
            await self._build_queue(ctx)
            return
        await self._summaries(ctx)
