"""Список проблем до опроса, создание проблем и ответы по регламенту (V3/02 §1, §6, решения 3.8, 3.10)."""

from .. import db, texts
from ..ai import prompts, validate
from . import store
from .util import asks_to_merge, count_phrase

T = texts.t
MAIN = validate.MAIN_KINDS


class Topics:
    # ------------------------------------------------------------------ темы

    def _main_topics(self, ctx) -> list[dict]:
        """Темы, которые ещё оформляются: не убраны и не зарегистрированы."""
        return [t for t in ctx.d.get("topics") or [] if t["kind"] in MAIN and not t.get("removed") and not t.get("registered")]

    def _removed_titles(self, ctx) -> list[str]:
        return [f"{t['title']}: {t['restatement']}"[:300] for t in ctx.d.get("topics") or [] if t.get("removed")]

    def _bind_quotes(self, topic: dict, known):
        """Цитата хранит само сообщение: номера m1, m2 нужны только модели."""
        for q in topic["quotes"]:
            q["mid"] = known.ids[q["message"]]

    def _unique(self, topics: list[dict]) -> list[dict]:
        """Повтор того же факта — не вторая проблема (A21-03): тот же вид и код с теми же цитатами."""
        out, seen = [], set()
        for t in topics:
            mark = (t["kind"], t["code"], tuple((q["message"], q["start"]) for q in t["quotes"]))
            if mark[2] and mark in seen:
                continue
            seen.add(mark)
            out.append(t)
        return out

    async def _topic_from_text(self, ctx, text: str) -> dict:
        """Тема без разбора ИИ: слова сотрудника как есть, без кода."""
        return {"tid": self._next_tid(ctx), "kind": "complaint", "code": None, "code_candidates": [], "title": "Экстренная ситуация",
                "restatement": validate.words("complaint", text[:500]), "quotes": [], "quote_failed": False, "regulation": None,
                "persons": [], "episodes": [], "danger": "none"}

    async def _registered_count(self, ctx) -> int:
        """Номера ранее зарегистрированных (экстренных) проблем закреплены: остальные идут после них (03 §2)."""
        return await db.pool().fetchval("SELECT count(*) FROM problems WHERE appeal_id = $1 AND final_order IS NOT NULL",
                                        ctx.d["appeal"])

    # ------------------------------------------------------------------ список

    async def _problem_list(self, ctx):
        others = [t for t in ctx.d.get("topics") or [] if t["kind"] not in MAIN and not t.get("removed")]
        kinds = {t["kind"] for t in others}
        main = self._main_topics(ctx)
        if "doc_order" in kinds:
            await ctx.say(T("SELF_SERVICE"))
        if "personal" in kinds:
            await ctx.say(T("PERSONAL_ONLY"))
        for t in others:
            t["removed"] = True
            if t["kind"] != "offtopic":
                t["redirected"] = True
        await self._store_removed(ctx)
        if not main:
            if kinds - {"offtopic"}:
                await self._close(ctx)
                return
            await ctx.say(T("OFF_TOPIC" if kinds else "LIST_EMPTY"))
            ctx.go("DESCRIPTION_CHECK")
            return
        if len(main) == 1 and main[0]["kind"] == "question":
            await self._confirm_list(ctx)
            return
        first = await self._registered_count(ctx) + 1
        lines = [f"{i}. {ctx.own(t, 'restatement') or ctx.own(t, 'title')}" for i, t in enumerate(main, first)]
        await ctx.say(T("PROBLEMS_CHECK", count_phrase=count_phrase(len(main), {t["kind"] for t in main}),
                        numbered_list="\n\n" + "\n".join(lines)), ctx.keys("PROBLEMS_CHECK", "list"))
        ctx.go("PROBLEM_LIST")

    async def b_list(self, ctx, v: str):
        if v == "0":
            await self._confirm_list(ctx)
        elif v in ("1", "2"):
            ctx.d["list_add"] = v == "2"
            await ctx.say(T("LIST_ADD" if v == "2" else "LIST_EDIT"))
            ctx.go("LIST_EDIT")
        else:
            main = self._main_topics(ctx)
            if len(main) == 1:
                await self._remove_topic(ctx, main[0])
                return
            first = await self._registered_count(ctx) + 1
            await ctx.say(T("LIST_REMOVE"), [ctx.key(str(i), "list_remove", t["tid"]) for i, t in enumerate(main, first)])
            ctx.go("LIST_REMOVE")

    async def m_PROBLEM_LIST(self, ctx):
        ctx.d["list_add"] = False
        await self.m_LIST_EDIT(ctx)

    async def m_LIST_EDIT(self, ctx):
        add = bool(ctx.d.get("list_add"))
        await self._mark(ctx, "description" if add else "edit")
        if not ctx.text:
            await ctx.repeat()
            return
        if asks_to_merge(ctx.text) and len(self._main_topics(ctx)) > 1 and not ctx.d.get("merge_note"):
            ctx.d["merge_note"] = True
            await ctx.say(T("ONE_PROBLEM_NOTE"), service=True)
            await self._problem_list(ctx)
            return
        await self._apply_list_edit(ctx, ctx.text, add)

    async def _apply_list_edit(self, ctx, instruction: str, add: bool = False):
        codes, regs = await self._codes(ctx)
        known = await self._messages(ctx)
        old = {t["tid"]: t for t in self._main_topics(ctx)}
        current = [{k: t[k] for k in ("tid", "title", "code", "kind", "restatement")} for t in old.values()]
        result = await self._ai(
            ctx, "edit_list", prompts.edit_list(("Добавить: " if add else "") + instruction, current, known.new,
                                                self._removed_titles(ctx)),
            lambda c, final: validate.analysis(c, codes, regs, known.texts, final))
        if result is None:
            # Список прежний, просьба не потеряна: новая тема идёт без кода, иначе — отметка специалисту.
            if add:
                topic = await self._topic_from_text(ctx, instruction)
                topic["title"] = "Добавленная проблема"
                ctx.d["topics"].append(topic)
            else:
                ctx.d["list_unparsed"] = True
            await self._problem_list(ctx)
            return
        topics = []
        for t in self._unique(result["topics"]):
            self._bind_quotes(t, known)
            prev = old.pop(t["tid"], None)
            if prev is None:
                t["tid"] = self._next_tid(ctx)
            else:
                for field in ("quotes", "persons", "episodes", "title_user", "restatement_user"):
                    t[field] = t[field] or prev.get(field) or t[field]
                t["quote_failed"] = t["quote_failed"] and not t["quotes"]
                if t["kind"] == prev["kind"]:
                    t["regulation"] = t["regulation"] or prev["regulation"]
            topics.append(t)
        for t in old.values():
            t["removed"] = True
        ctx.d["topics"] = [t for t in ctx.d["topics"] if t.get("removed") or t.get("registered")] + topics
        await self._judge(ctx, result["danger"])

    async def b_list_remove(self, ctx, tid: str):
        await self._remove_topic(ctx, next(t for t in self._main_topics(ctx) if t["tid"] == tid))

    async def m_LIST_REMOVE(self, ctx):
        await self._mark(ctx, "edit")
        main = self._main_topics(ctx)
        n = int(ctx.text) - await self._registered_count(ctx) if ctx.text.isdigit() else 0
        if 1 <= n <= len(main):
            await self._remove_topic(ctx, main[n - 1])
            return
        await ctx.say(T("INVALID_ITEM_NUMBER"), service=True)
        await ctx.repeat()

    async def _remove_topic(self, ctx, topic: dict):
        """Убрано из списка до опроса — ошибка распознавания, ничего не передаётся (решение 3.10)."""
        n = await self._registered_count(ctx) + self._main_topics(ctx).index(topic) + 1
        topic["removed"] = True
        await ctx.say(T("LIST_REMOVED", n=n))
        await self._problem_list(ctx)

    # ------------------------------------------------------------------ проблемы в БД

    async def _store_removed(self, ctx):
        """Убранные темы остаются в архиве со своим статусом (A3-19)."""
        for t in ctx.d.get("topics") or []:
            if t.get("removed") and not t.get("stored"):
                await self._save_topic(ctx, t, "redirected" if t.get("redirected") else "removed")
                t["stored"] = True

    async def _create_problems(self, ctx, refresh: bool = False):
        """Проблемы для активных тем. refresh — список подтверждён заново: обновить и уже созданные."""
        for t in self._main_topics(ctx):
            if refresh or t["tid"] not in (ctx.d.get("pids") or {}):
                await self._save_topic(ctx, t, "draft")

    async def _save_topic(self, ctx, t: dict, status: str) -> str:
        typ = (await self._snapshot(ctx))["types"].get(t.get("code") or "")
        cat_id = await db.pool().fetchval("SELECT id FROM categories WHERE code = $1", typ["code"]) if typ else None
        dept_id = await db.pool().fetchval("SELECT id FROM departments WHERE key = $1", typ["department"]) \
            if typ and typ.get("department") else None
        reg_id = await db.pool().fetchval("SELECT id FROM regulations WHERE external_id = $1", t["regulation"]) \
            if t.get("regulation") else None
        async with db.pool().acquire() as conn, conn.transaction():
            pid = await conn.fetchval(
                "INSERT INTO problems(appeal_id, temp_id, title, title_user, restatement, restatement_user, kind, category_id, "
                "department_id, classifier_snapshot, base_priority, current_priority, regulation_id, status, position) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$11,$12,$13, "
                "(SELECT COALESCE(MAX(position), 0) + 1 FROM problems WHERE appeal_id = $1)) "
                "ON CONFLICT (appeal_id, temp_id) DO UPDATE SET title = EXCLUDED.title, title_user = EXCLUDED.title_user, "
                "restatement = EXCLUDED.restatement, restatement_user = EXCLUDED.restatement_user, kind = EXCLUDED.kind, "
                "category_id = EXCLUDED.category_id, department_id = EXCLUDED.department_id, "
                "classifier_snapshot = EXCLUDED.classifier_snapshot, base_priority = EXCLUDED.base_priority, "
                "current_priority = EXCLUDED.current_priority, regulation_id = EXCLUDED.regulation_id, status = EXCLUDED.status "
                "RETURNING id",
                ctx.d["appeal"], t["tid"], t["title"] or "Проблема", t.get("title_user") or "", t["restatement"],
                t.get("restatement_user") or "", t["kind"], cat_id, dept_id, typ and catalog_fields(typ),
                (typ or {}).get("priority", "P2"), reg_id, status)
            if cat_id:
                await conn.execute(
                    "INSERT INTO classifications(problem_id, revision, category_id, assigned_by, reason) SELECT $1::uuid, "
                    "COALESCE(MAX(revision), 0) + 1, $2::uuid, 'ai', 'первичный разбор' FROM classifications WHERE problem_id = $1 "
                    "HAVING COALESCE((array_agg(category_id ORDER BY revision DESC))[1] <> $2::uuid, TRUE)", pid, cat_id)
            await conn.execute("DELETE FROM problem_quotes WHERE problem_id = $1", pid)
            for q in t["quotes"]:
                await self._add_quote(conn, pid, q)
            for table in ("persons", "episodes"):
                for x in t.get(table) or []:
                    extra = (x["name"], x["role"]) if table == "persons" else ()
                    await conn.execute(
                        f"INSERT INTO {table}(problem_id, key, label{', full_name, role' if extra else ''}) "
                        f"VALUES ($1, $2, $3{', $4, $5' if extra else ''}) "
                        "ON CONFLICT (problem_id, key) DO UPDATE SET label = EXCLUDED.label", pid, x["key"], x["label"], *extra)
        ctx.d.setdefault("pids", {})[t["tid"]] = str(pid)
        for reason, holds in (("сбой разбора ИИ", t.get("fallback")), ("тип не определён", typ is None),
                              ("цитата не подтверждена", t.get("quote_failed") and not t["quotes"]),
                              ("правка списка не разобрана", ctx.d.get("list_unparsed"))):
            if status == "draft":
                await (store.add_reason if holds else store.drop_reason)(pid, reason)
        return str(pid)

    async def _add_quote(self, conn, pid, q: dict):
        await conn.execute("INSERT INTO problem_quotes(problem_id, message_id, start_offset, end_offset, text, translation) "
                           "VALUES ($1, $2, $3, $4, $5, $6)", pid, q["mid"], q["start"], q["end"], q["text"],
                           q.get("translation") or "")

    # ------------------------------------------------------------------ вопросы без нарушения

    async def _confirm_list(self, ctx):
        await self._create_problems(ctx, refresh=True)
        regs = (await self._snapshot(ctx)).get("regulations") or {}
        ctx.d["info_queue"] = [t["tid"] for t in self._main_topics(ctx) if t["kind"] == "question" and t.get("regulation") in regs]
        await self._next_info(ctx)

    async def _next_info(self, ctx):
        queue = ctx.d["info_queue"]
        if queue:
            topic = next(t for t in ctx.d["topics"] if t["tid"] == queue[0])
            reg = (await self._snapshot(ctx))["regulations"][topic["regulation"]]
            await ctx.say(T("INFO_ANSWER", regulation_text=reg["text"]), ctx.keys("INFO_ANSWER", "info"))
            ctx.go("INFO_ANSWER")
        elif not self._main_topics(ctx):
            await ctx.say(T("INFO_DONE"))  # все вопросы закрыты регламентом
            await self._close(ctx)
        else:
            await self._start_questions(ctx)

    async def b_info(self, ctx, v: str):
        if v != "0":
            await ctx.say(T("INFO_CLARIFY"))
            ctx.go("INFO_CLARIFY")
            return
        tid = ctx.d["info_queue"].pop(0)
        await db.pool().execute("UPDATE problems SET status = 'redirected', closed_reason = 'regulation_understood' "
                                "WHERE id = $1", ctx.d["pids"][tid])
        next(t for t in ctx.d["topics"] if t["tid"] == tid).update(removed=True, stored=True)
        await self._next_info(ctx)

    async def m_INFO_CLARIFY(self, ctx):
        await self._mark(ctx, "clarification")
        if not ctx.text:
            await ctx.repeat()
            return
        pid = ctx.d["pids"][ctx.d["info_queue"].pop(0)]
        ctx.d["clarified"] = True
        await db.pool().execute("UPDATE problems SET summary_text = restatement || ' Уточнение сотрудника: ' || $2 WHERE id = $1",
                                pid, ctx.text)
        await self._next_info(ctx)

    m_INFO_ANSWER = m_INFO_CLARIFY  # текст вместо кнопки — это и есть оставшийся вопрос


def catalog_fields(typ: dict) -> dict:
    return {k: typ[k] for k in ("code", "name", "kind", "department", "priority", "requires_confirmation")}
