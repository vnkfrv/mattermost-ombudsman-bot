"""
Правка и удаление сообщений сотрудника (V3/13 §4.4, проверка T67). Прежняя версия остаётся в архиве.
До регистрации факты перепроверяются: ответ или цитата, которых в новом тексте нет, снимаются. После
регистрации отправленный пакет не меняется: новый текст уходит дополнением, удаление видно в архиве.
"""

from .. import db, texts
from ..ai import validate
from . import store
from .util import is_refusal, is_unknown

T = texts.t
LIST_STATES = ("PROBLEM_LIST", "LIST_EDIT", "LIST_REMOVE", "INFO_ANSWER", "INFO_CLARIFY")
AFTER_SUMMARY = ("FILE_SCOPE", "SUMMARY", "WITHDRAW_CHECK", "CARD_ADDITION", "EDIT_SELECT", "EDIT_VALUE", "FILES_EDIT",
                 "CANCEL_ONLY", "PROFILE", "PROFILE_CHECK", "PROFILE_EDIT")
FACTS = ("description", "answer", "addition", "clarification", "edit")


class Edits:
    async def on_post_edited(self, mm_user_id: str, channel_id: str, post_id: str, text: str):
        await self._post_changed(mm_user_id, channel_id, post_id, text or "", "edited")

    async def on_post_deleted(self, mm_user_id: str, channel_id: str, post_id: str):
        await self._post_changed(mm_user_id, channel_id, post_id, "", "deleted")

    async def _post_changed(self, mm_user_id: str, channel_id: str, post_id: str, text: str, event: str):
        async with self._lock(mm_user_id):
            old = await store.current_message(post_id)
            if old is None:
                if not await store.known_post(post_id):
                    await store.add_gap(channel_id, post_id, text)
                return
            if old["event"] in ("deleted", "gap") or (event == "edited" and (text.strip() == old["text"].strip()
                                                                              or old["voice_file_id"])):
                return  # закрепили, поменяли вложение или повтор события: текст прежний
            session = await store.session_by_id(old["session_id"])
            new = {"id": await store.add_version(old, text, event), "text": text.strip()}
            if event == "edited":
                await self._tell_recipients(old, new)
            if session["closed_at"] or old["purpose"] not in FACTS:
                return
            user = await store.user(mm_user_id)
            ctx = S_for(self, user, session)
            async with self._event(ctx):
                await self._recheck(ctx, old, new)

    async def _linked(self, old: dict) -> list[dict]:
        """Зарегистрированные проблемы, в которые вошло сообщение: по дополнению, цитате или ответу, иначе все."""
        rows = [dict(r) for r in await db.pool().fetch(
            "SELECT p.*, (EXISTS (SELECT 1 FROM delivery_packages d WHERE d.appeal_id = p.appeal_id AND d.kind = 'FOLLOWUP' "
            "AND d.content->>'message_id' = ANY($2) AND d.content->'problems' ? p.id::text) "
            "OR EXISTS (SELECT 1 FROM problem_quotes q WHERE q.problem_id = p.id AND q.message_id::text = ANY($2)) "
            "OR EXISTS (SELECT 1 FROM question_instances i WHERE i.problem_id = p.id AND i.source_message_id::text = ANY($2))) "
            "AS linked FROM problems p WHERE p.appeal_id = $1 AND p.final_order IS NOT NULL AND p.status NOT IN "
            "('closed', 'cancelled', 'withdrawn') ORDER BY p.final_order", old["appeal_id"], [str(old["id"]), str(old["previous_id"])])]
        return [r for r in rows if r["linked"]] or rows

    async def _tell_recipients(self, old: dict, new: dict):
        if old["appeal_id"] and old["purpose"] in FACTS + ("followup",):
            for p in await self._linked(old):
                await self._followup_post(p["appeal_id"], p["id"], new["text"], [], new["id"])

    # ------------------------------------------------------------------ до регистрации

    async def _recheck(self, ctx, old: dict, new: dict):
        state = ctx.state
        if old["purpose"] == "description":
            if state == "DESCRIPTION_CHECK" and ctx.s["word_count"]:
                await self._after_description(ctx, first=False)  # сравнит с прежним числом слов: порог мог быть пройден
                return
            ctx.s["word_count"] = await self._count_words(ctx)
            if state in ("DESCRIPTION_CHECK", "DESCRIPTION"):
                return
        if not ctx.d.get("topics"):
            return
        affected = await self._recheck_facts(ctx, old, new)
        ctx.note(f"Сообщение изменено: перепроверено проблем {len(affected)}")
        if state in LIST_STATES:
            ctx.d["list_add"] = False
            await self._apply_list_edit(ctx, "Сотрудник исправил или удалил своё сообщение. Составь список по действующим сообщениям.")
        elif state in AFTER_SUMMARY:
            live = [str(p["id"]) for p in await self._cards(ctx)]
            pids = [p for p in affected if p in live] or (live if old["purpose"] == "description" else [])
            if not pids:
                return
            if await self._missing(ctx):
                await self._unconfirm(ctx, pids)
                ctx.d.update(after_base="recard", recard_pids=pids, recard_text=new["text"])
                await self._build_queue(ctx)
            else:
                await self._recard(ctx, pids, changed={"q": "сообщение сотрудника", "old": "", "new": new["text"] or "удалено"})
        elif state == "STANDARD_QUESTIONS":
            current = ctx.d["current"]
            ctx.d["queue"] = [current] + [q for q in await self._missing(ctx) if q != current]

    async def _recheck_facts(self, ctx, old: dict, new: dict) -> list[str]:
        """Перенести цитаты и ответы на новую версию или снять их. Возвращает затронутые проблемы."""
        affected = []
        for q in await db.pool().fetch("SELECT q.*, p.final_order FROM problem_quotes q JOIN problems p ON p.id = q.problem_id "
                                       "WHERE q.message_id = $1 AND p.final_order IS NULL", old["id"]):
            found = validate.find_quote(q["text"], {"new": new["text"]})
            if found:
                await db.pool().execute("UPDATE problem_quotes SET message_id = $2, start_offset = $3, end_offset = $4 WHERE id = $1",
                                        q["id"], new["id"], found[1], found[2])
            else:
                await db.pool().execute("DELETE FROM problem_quotes WHERE id = $1", q["id"])
                affected.append(str(q["problem_id"]))
        for t in ctx.d["topics"]:
            kept = []
            for q in t["quotes"]:
                if q["mid"] == str(old["id"]):
                    found = validate.find_quote(q["text"], {"new": new["text"]})
                    if not found:
                        continue
                    q.update(mid=str(new["id"]), start=found[1], end=found[2])
                kept.append(q)
            t["quotes"] = kept
        rows = await db.pool().fetch("SELECT i.id FROM question_instances i JOIN problems p ON p.id = i.problem_id "
                                     "WHERE i.source_message_id = $1 AND p.final_order IS NULL AND i.state <> 'missing'", old["id"])
        for r in rows:
            inst = await store.instance(r["id"])
            affected.append(str(inst["problem_id"]))
            quote = inst["source_quote"]
            whole = validate.norm(quote) == validate.norm(old["text"])
            if new["text"] and whole:  # сообщение было ответом на вопрос — новый текст и есть новый ответ
                state = "refused" if is_refusal(new["text"]) else "unknown" if is_unknown(new["text"]) else "answered"
                await store.set_answer(inst["id"], state, new["text"] if state == "answered" else "", "edit", new["id"], new["text"])
            elif new["text"] and quote and validate.find_quote(quote, {"new": new["text"]}):
                await db.pool().execute("UPDATE question_instances SET source_message_id = $2 WHERE id = $1", inst["id"], new["id"])
            else:
                await store.set_answer(inst["id"], "missing", "", "recheck", new["id"])
        return list(dict.fromkeys(affected))


def S_for(engine, user, session):
    from .engine import S  # модуль ядра импортирует этот: ссылка разрешается при вызове
    return S(engine, user, session)
