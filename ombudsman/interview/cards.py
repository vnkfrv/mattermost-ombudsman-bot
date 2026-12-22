"""Сводки, файлы без проблемы, карточки проблем и их исправление (V3/02 §1, §5, решения 3.6, 3.10, 3.17)."""

from .. import db, texts
from ..ai import prompts, validate
from . import language, store
from .questions import asks_for_file
from .topics import catalog_fields

T = texts.t


def shown_value(ctx, inst: dict) -> str:
    """Ответ для сотрудника; выбор из каталога — на его языке."""
    if inst["state"] in ("unknown", "refused"):
        return ctx.t("VALUE_UNKNOWN" if inst["state"] == "unknown" else "VALUE_REFUSED")
    if inst["options_user"] and inst["value"] in inst["answer_options"]:
        return inst["options_user"][inst["answer_options"].index(inst["value"])]
    return inst["value"]


def question_text(inst: dict) -> str:
    about = f" ({inst['about']})" if inst["about"] else ""
    return (inst["prompt_user"] or inst["prompt_snapshot"]) + about


class Cards:
    # ------------------------------------------------------------------ сводки (вызов 5)

    async def _summaries(self, ctx):
        problems = await self._live_problems(ctx)
        await self._summarize(ctx, problems)
        await self._file_scopes(ctx)

    async def _summarize(self, ctx, problems: list[dict], changed: dict | None = None, instruction: str = ""):
        """Сводки проблем одним вызовом. changed — {вопрос, было, стало}: правка общего ответа (T24)."""
        known = await self._messages(ctx)
        codes, _ = await self._codes(ctx)
        kinds, payload = {}, []
        for p in problems:
            tid = self._tid(ctx, p["id"])
            kinds[tid] = p["kind"]
            item = {"pid": tid, "kind": p["kind"], "code": (p["classifier_snapshot"] or {}).get("code"), "title": p["title"],
                    "restatement": p["summary_text"] or p["restatement"],
                    "answers": self._untold(ctx, await store.instances(p["id"])),
                    "files": [f["name"] for f in await store.problem_files(p["id"])]}
            payload.append({**item, **({"changed": changed} if changed else {}),
                            **({"instruction": instruction} if instruction else {})})
        if not payload:
            return
        stale = (changed or {}).get("old", "")
        result = await self._ai(ctx, "summaries", prompts.summaries(payload, known.new),
                                lambda c, final: validate.summaries(c, kinds, codes, known.texts, final, stale))
        for p in problems:
            item = result["problems"].get(self._tid(ctx, p["id"])) if result else None
            await self._apply_summary(ctx, p, item, known, stale, instruction)

    async def _apply_summary(self, ctx, p: dict, item: dict | None, known, stale: str = "", addition: str = ""):
        pid = p["id"]
        if item is None:
            await self._plain_summary(p, stale, addition)
        else:
            await store.drop_reason(pid, "сводка без ИИ")
            await db.pool().execute("UPDATE problems SET summary_text = $2, summary_user = $3, summary_official = $4 WHERE id = $1",
                                    pid, item["summary"], item["summary_user"], item["official"])
            if item["quotes"]:
                async with db.pool().acquire() as conn, conn.transaction():
                    await conn.execute("DELETE FROM problem_quotes WHERE problem_id = $1", pid)
                    for q in item["quotes"]:
                        await self._add_quote(conn, pid, {**q, "mid": known.ids[q["message"]]})
            if item["manual_reason"]:
                await store.add_reason(pid, item["manual_reason"][:150])
            await self._set_code(ctx, p, item.get("code"))
        has_quote = await db.pool().fetchval("SELECT count(*) FROM problem_quotes WHERE problem_id = $1", pid)
        await (store.drop_reason if has_quote else store.add_reason)(pid, "цитата не подтверждена")

    async def _plain_summary(self, p: dict, stale: str, addition: str):
        """Суть без ИИ: подтверждённый пересказ. Прежнее значение исправленного ответа в неё не попадает."""
        old = validate.norm(stale)
        base = next((x for x in (p["summary_text"], p["restatement"], p["title"]) if x and not (old and old in validate.norm(x))),
                    "описание уточнено в ответах")
        text = validate.words(p["kind"], base) + (f" Уточнение: {addition}" if addition else "")
        await db.pool().execute("UPDATE problems SET summary_text = $2, summary_user = '', summary_official = '' WHERE id = $1",
                                p["id"], text)
        await store.add_reason(p["id"], "сводка без ИИ")

    async def _set_code(self, ctx, p: dict, code: str | None):
        """Окончательный код. Другие причины ручного разбора остаются: код их не снимает."""
        current = (p["classifier_snapshot"] or {}).get("code")
        if not code or code == current:
            return
        typ = (await self._snapshot(ctx))["types"][code]
        cat_id = await db.pool().fetchval("SELECT id FROM categories WHERE code = $1", code)
        dept = await db.pool().fetchval("SELECT id FROM departments WHERE key = $1", typ.get("department"))
        await db.pool().execute("UPDATE problems SET category_id = $2, department_id = $3, classifier_snapshot = $4, "
                                "base_priority = $5, current_priority = $5 WHERE id = $1", p["id"], cat_id, dept,
                                catalog_fields(typ), typ["priority"])
        await db.pool().execute("INSERT INTO classifications(problem_id, revision, category_id, assigned_by, reason) SELECT $1::uuid, "
                                "COALESCE(MAX(revision), 0) + 1, $2::uuid, 'ai', 'итоговое типирование' FROM classifications "
                                "WHERE problem_id = $1::uuid", p["id"], cat_id)
        await store.drop_reason(p["id"], "тип не определён")
        ctx.note(f"Итоговый код проблемы «{p['title']}»: {code} (был {current or 'не определён'})")

    # ------------------------------------------------------------------ файлы, не отнесённые к проблеме

    async def _file_scopes(self, ctx):
        """Файл без проблемы: связь выбирает сотрудник, сам бот файл никуда не отнесёт (T61)."""
        pending = [f for f in await store.files(ctx.s["id"]) if f["scope"] == "pending"]
        problems = await self._live_problems(ctx)
        if not pending or not problems:
            await self._show_card(ctx)
            return
        f = pending[0]
        keys = [ctx.key(ctx.t("PROBLEM_LABEL", n=await self._number(ctx, p["id"]), title=ctx.own(p, "title"))[:60], "file_scope",
                        f"{f['id']}:{p['id']}") for p in problems]
        _, common, excluded = ctx.buttons("FILE_SCOPE")
        keys += [ctx.key(common, "file_scope", f"{f['id']}:common")] if len(problems) > 1 else []
        keys.append(ctx.key(excluded, "file_scope", f"{f['id']}:excluded"))
        await ctx.say(ctx.t("FILE_SCOPE", filename=f["name"]), keys)
        ctx.go("FILE_SCOPE")

    async def b_file_scope(self, ctx, v: str):
        fid, target = v.split(":", 1)
        if target in ("common", "excluded"):
            await db.pool().execute("UPDATE files SET scope = $2 WHERE id = $1", fid, target)
        else:
            await store.attach_file(fid, target)
        if target == "common":
            await self._unconfirm(ctx, [p["id"] for p in await self._cards(ctx)])
        elif target != "excluded":
            await self._unconfirm(ctx, [target])
        await self._file_scopes(ctx)

    # ------------------------------------------------------------------ карточки

    async def _cards(self, ctx) -> list[dict]:
        return [p for p in await self._live_problems(ctx) if p["kind"] != "question"]

    async def _unconfirm(self, ctx, pids: list):
        """Состав карточки изменился — прежнее подтверждение снято (T24)."""
        await db.pool().execute("UPDATE problems SET status = 'draft', confirmed_at = NULL WHERE id = ANY($1) "
                                "AND status = 'confirmed'", [str(p) for p in pids])

    async def _card_text(self, ctx, p: dict, hint: str) -> str:
        """Карточка по шаблону SUMMARY: суть, цитаты, ответы, файлы."""
        parts = language.CARD.match(ctx.t("SUMMARY"))
        before, summary, words, _, files_label, question = [x.strip() for x in parts.groups()]
        quotes = [q["text"] for q in await db.pool().fetch(
            "SELECT q.text FROM problem_quotes q JOIN messages m ON m.id = q.message_id WHERE q.problem_id = $1 "
            "ORDER BY m.created_at, q.start_offset", p["id"])]
        answers = [f"• {question_text(i)} — {shown_value(ctx, i)}" for i in await store.instances(p["id"])
                   if i["state"] in ("answered", "unknown", "refused")]
        files = [f["name"] for f in await store.problem_files(p["id"])]
        essence = (p["summary_user"] if ctx.s["language"] != language.RU else "") or p["summary_text"] \
            or ctx.own(p, "restatement")
        label = ctx.t("PROBLEM_LABEL", n=await self._number(ctx, p["id"]), title=ctx.own(p, "title"))
        return "\n\n".join(x for x in (
            f"{before} **{label}**".strip(), f"{summary} {essence}",
            f"{words} «" + "»; «".join(quotes) + "»" if quotes else "", "\n".join(answers),
            f"{files_label} " + ", ".join(f"«{f}»" for f in files) if files else ctx.t("NO_FILES"), hint, question) if x)

    async def _show_card(self, ctx, pid=None, changed: bool = False):
        """Карточка pid, если её ещё нужно подтвердить, иначе первая неподтверждённая."""
        cards = await self._cards(ctx)
        waiting = [p for p in cards if p["status"] != "confirmed"]
        if not waiting:
            await self._after_cards(ctx)
            return
        p = next((x for x in waiting if str(x["id"]) == str(pid)), waiting[0])
        last = len(waiting) == 1 and any(x["kind"] == "complaint" for x in cards)
        text = await self._card_text(ctx, p, ctx.t("LAST_SUMMARY_HINT") if last else "")
        await ctx.say((ctx.t("CARD_CHANGED") + "\n\n" if changed else "") + text, ctx.keys("SUMMARY", "card"))
        ctx.d["card_pid"] = str(p["id"])
        ctx.go("SUMMARY")

    async def b_card(self, ctx, v: str):
        pid = ctx.d["card_pid"]
        if v == "0":
            async with db.pool().acquire() as conn, conn.transaction():
                quotes = [r["text"] for r in await conn.fetch("SELECT text FROM problem_quotes WHERE problem_id = $1", pid)]
                await conn.execute("UPDATE problems SET status = 'confirmed', confirmed_at = now() WHERE id = $1", pid)
                await conn.execute(
                    "INSERT INTO summary_versions(problem_id, revision, text, quotes, confirmed_at) SELECT p.id, "
                    "COALESCE((SELECT MAX(revision) FROM summary_versions WHERE problem_id = p.id), 0) + 1, "
                    "COALESCE(NULLIF(p.summary_text, ''), p.restatement), $2, now() FROM problems p WHERE p.id = $1", pid, quotes)
            await self._show_card(ctx)
        elif v == "1":
            await self._edit_select(ctx, pid)
        else:
            await ctx.say(ctx.t("WITHDRAW_CHECK", n=await self._number(ctx, pid)), ctx.keys("WITHDRAW_CHECK", "withdraw_card"))
            ctx.go("WITHDRAW_CHECK")

    async def b_withdraw_card(self, ctx, v: str):
        pid = ctx.d["card_pid"]
        if v == "0":
            n = await self._number(ctx, pid)
            await db.pool().execute("UPDATE problems SET status = 'cancelled' WHERE id = $1", pid)
            await ctx.say(ctx.t("CANCELLED_NOTICE", n=n))
        await self._show_card(ctx, pid)

    async def _after_cards(self, ctx):
        problems = await self._live_problems(ctx)
        if not problems:
            await ctx.say(ctx.t("CANCEL_ONLY"), ctx.keys("CANCEL_ONLY", "cancel_only"))
            ctx.go("CANCEL_ONLY")
        elif any(p["kind"] == "complaint" for p in problems):
            if not ctx.d.get("profile"):
                ctx.d["profile"] = await self._tag_profile(ctx)
            await self._profile_next(ctx)
        else:
            await self._register(ctx, profile=await self._tag_profile(ctx))

    async def b_cancel_only(self, ctx, v: str):
        if v == "0":
            await self._register(ctx, profile=await self._tag_profile(ctx))
            return
        await db.pool().execute("UPDATE problems SET status = 'draft' WHERE appeal_id = $1 AND status = 'cancelled' "
                                "AND final_order IS NULL", ctx.d["appeal"])
        await self._show_card(ctx)

    # ------------------------------------------------------------------ дополнение на карточке

    async def m_SUMMARY(self, ctx):
        files = await self._mark(ctx, "addition")
        if not ctx.text and not files:
            return
        held = ctx.d.setdefault("card_addition", {"messages": [], "files": []})
        held["messages"].append(str(ctx.msg_id))
        held["files"] += [f["id"] for f in files]
        if ctx.state == "CARD_ADDITION":
            await ctx.repeat()
            return
        await ctx.say(ctx.t("CARD_ADDITION_CHECK", n=await self._number(ctx, ctx.d["card_pid"])),
                      ctx.keys("CARD_ADDITION_CHECK", "card_add"))
        ctx.go("CARD_ADDITION")

    m_WITHDRAW_CHECK = m_CARD_ADDITION = m_SUMMARY

    async def b_card_add(self, ctx, v: str):
        held, pid = ctx.d.pop("card_addition", None) or {"messages": [], "files": []}, ctx.d["card_pid"]
        if v != "0":
            await db.pool().execute("UPDATE messages SET purpose = 'declined' WHERE id = ANY($1)", held["messages"])
            await db.pool().execute("UPDATE files SET scope = 'excluded' WHERE id = ANY($1)", held["files"])
            await self._show_card(ctx, pid)
            return
        for fid in held["files"]:
            await store.attach_file(fid, pid)
        rows = await db.pool().fetch("SELECT text FROM messages WHERE id = ANY($1) ORDER BY created_at", held["messages"])
        await self._recard(ctx, [pid], "\n".join(r["text"] for r in rows if r["text"]))

    # ------------------------------------------------------------------ исправление карточки

    async def _edit_select(self, ctx, pid):
        items, lines = [], []
        for inst in await store.instances(pid):
            if inst["state"] in ("answered", "unknown", "refused"):
                items.append({"kind": "answer", "id": str(inst["id"])})
                lines.append(f"{question_text(inst)} — {shown_value(ctx, inst)}")
        items += [{"kind": "description"}, {"kind": "files"}]
        files = ", ".join(f"«{f['name']}»" for f in await store.problem_files(pid))
        lines += [ctx.t("EDIT_DESCRIPTION"), ctx.t("EDIT_FILES") + (f" — {files}" if files else "")]
        ctx.d["edit"] = {"pid": str(pid), "items": items}
        listing = "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))
        await ctx.say(ctx.t("ASK_EDIT_NUMBER", numbered_items="\n\n" + listing))
        ctx.go("EDIT_SELECT")

    async def m_EDIT_SELECT(self, ctx):
        items = ctx.d["edit"]["items"]
        if not ctx.text.isdigit() or not 1 <= int(ctx.text) <= len(items):
            await ctx.say(ctx.t("INVALID_ITEM_NUMBER"), service=True)
            return
        n = int(ctx.text)
        item = items[n - 1]
        ctx.d["edit"]["item"] = n - 1
        if item["kind"] == "files":
            await self._files_edit(ctx)
            return
        hint, keys = "", []
        if item["kind"] == "answer":
            hint, keys = await self._hint(ctx, await store.instance(item["id"]))
            keys = [{**k, "action": "edit_value"} for k in keys]
        ctx.d["format_retry"] = False
        await ctx.say(ctx.t("ASK_NEW_VALUE", item_number=n, field_hint=hint).strip(), keys)
        ctx.go("EDIT_VALUE")

    async def m_EDIT_VALUE(self, ctx):
        edit = ctx.d["edit"]
        item = edit["items"][edit["item"]]
        if item["kind"] == "answer":
            inst = await store.instance(item["id"])
            answer = await self._read_answer(ctx, inst, "edit")
            if answer:
                await self._change_answer(ctx, inst, *answer, "edit", ctx.msg_id, ctx.text)
            return
        files = await self._mark(ctx, "edit", problem_id=edit["pid"])
        if ctx.text or files:
            await self._recard(ctx, [edit["pid"]], ctx.text)

    async def b_edit_value(self, ctx, v: str):
        edit = ctx.d["edit"]
        inst = await store.instance(edit["items"][edit["item"]]["id"])
        await self._change_answer(ctx, inst, *self._button_value(ctx, inst, v), "edit")

    async def _change_answer(self, ctx, inst: dict, state: str, value: str, source: str, message_id=None, quote: str = ""):
        """Новая версия ответа. Прежнее значение уходит из сути и цитат, история сохраняется (A22-06)."""
        pid = ctx.d["edit"]["pid"]
        if (state, validate.norm(value)) == (inst["state"], validate.norm(inst["value"])):
            await self._show_card(ctx, pid)
            return
        pids = await self._store_answer(ctx, inst, state, value, source, message_id, quote)
        await self._drop_quotes(pids, inst["source_message_id"], inst["source_quote"] or inst["value"])
        ctx.note("Новая версия ответа сохранена, прежняя — в истории")
        old = "" if asks_for_file(inst) else inst["value"]
        if old and validate.norm(old) in validate.norm(value):
            old = ""  # новое значение дополняет прежнее: «9 декабря» → «9 декабря вечером»
        await self._recard(ctx, [pid] + [p for p in pids if p != pid], changed={
            "q": inst["prompt_snapshot"], "old": old, "new": value or state})

    async def _drop_quotes(self, pids: list, message_id, quote: str):
        """Цитата с исправленным значением больше не слова сотрудника о проблеме."""
        if not message_id or not quote:
            return
        rows = await db.pool().fetch("SELECT id, text FROM problem_quotes WHERE problem_id = ANY($1) AND message_id = $2", pids, message_id)
        gone = [r["id"] for r in rows if validate.norm(quote) in validate.norm(r["text"])
                or validate.norm(r["text"]) in validate.norm(quote)]
        await db.pool().execute("DELETE FROM problem_quotes WHERE id = ANY($1)", gone)

    async def _recard(self, ctx, pids: list, instruction: str = "", changed: dict | None = None):
        """Пересборка сути после правки. Один вызов ИИ на все затронутые карточки; без нового текста вызова нет."""
        pids = [str(p) for p in pids]
        await self._unconfirm(ctx, pids)
        problems = [p for p in await self._live_problems(ctx) if str(p["id"]) in pids]
        if (instruction or changed) and len(problems) == 1:
            p = problems[0]
            known, stale = await self._messages(ctx), (changed or {}).get("old", "")
            codes, _ = await self._codes(ctx)
            data = {"pid": self._tid(ctx, p["id"]), "kind": p["kind"], "code": (p["classifier_snapshot"] or {}).get("code"), "title": p["title"],
                    "summary": p["summary_text"] or p["restatement"], "instruction": instruction, "changed": changed,
                    "answers": self._untold(ctx, await store.instances(p["id"])), "messages": known.new}
            item = await self._ai(ctx, "edit_card", prompts.edit_card(data),
                                  lambda c, final: validate.card(c, known.texts, codes, p["kind"], stale, final))
            await self._apply_summary(ctx, p, item, known, stale, instruction)
        elif instruction or changed:
            await self._summarize(ctx, problems, changed, instruction)
        await self._show_card(ctx, pids[0], changed=True)

    # ------------------------------------------------------------------ состав файлов

    async def _files_edit(self, ctx):
        files = await store.problem_files(ctx.d["edit"]["pid"])
        listing = "\n" + "\n".join(f"{i}. {f['name']}" for i, f in enumerate(files, 1)) if files \
            else ctx.t("NO_FILES").rstrip(".").lower()
        await ctx.say(ctx.t("FILES_EDIT", numbered_files=listing), ctx.keys("FILES_EDIT", "files_done"))
        ctx.d["edit"]["files"] = [str(f["id"]) for f in files]
        ctx.go("FILES_EDIT")

    async def m_FILES_EDIT(self, ctx):
        edit = ctx.d["edit"]
        pid, listed = edit["pid"], edit.get("files", [])
        added = await self._mark(ctx, "edit", problem_id=pid)
        if added:
            edit["touched"] = True
            await self._close_materials(ctx, pid)
        elif ctx.text.isdigit() and 1 <= int(ctx.text) <= len(listed):
            others = [str(p["id"]) for p in await self._live_problems(ctx) if str(p["id"]) != pid]
            await store.detach_file(listed[int(ctx.text) - 1], pid, others)
            edit["touched"] = True
        elif not ctx.file_ids:
            await ctx.say(ctx.t("INVALID_ITEM_NUMBER"), service=True)
        await self._files_edit(ctx)

    async def b_files_done(self, ctx, v: str):
        pid, touched = ctx.d["edit"]["pid"], ctx.d["edit"].get("touched", False)
        if touched:
            await self._unconfirm(ctx, [pid])
        await self._show_card(ctx, pid, changed=touched)
