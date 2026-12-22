"""Угроза и экстренная регистрация (V3/02 §4, решения 3.4 и 3.13)."""

from .. import db, settings, texts
from . import register, store
from .util import appeal_number, normalize_phone

T = texts.t


class Emergency:
    async def _judge(self, ctx, danger: str, emergency: bool = False):
        """Оценка угрозы после разбора или правки списка. Срочной считается только своя проблема (A21-05)."""
        topics = self._main_topics(ctx)
        current = [t["tid"] for t in topics if t["danger"] == "current"]
        unclear = [t["tid"] for t in topics if t["danger"] == "unclear"]
        if danger == "current" or current:
            await self._alarm(ctx, current or [t["tid"] for t in topics[:1]], "list")
        elif (danger == "unclear" or unclear) and not ctx.d.get("danger_checked"):
            await self._check_danger(ctx, unclear or [t["tid"] for t in topics[:1]], "list")
        else:
            if emergency:
                await ctx.say(T("EMERGENCY_NOT_CONFIRMED"))
            await self._problem_list(ctx)

    async def _alarm(self, ctx, tids: list, resume: str):
        """Явная текущая угроза. resume — куда вернуться с остальными темами."""
        ctx.d.update(danger_tids=tids, resume=resume)
        if resume != "list" or ctx.s["entry_mode"] != "emergency":
            await ctx.say(ctx.t("CRITICAL_112"))
        await self._emergency_phone(ctx)

    async def _resume(self, ctx):
        mode = ctx.d.pop("resume", "list")
        await {"list": self._problem_list, "shared": self._next_shared, "topics": self._next_new_topic}[mode](ctx)

    async def _check_danger(self, ctx, tids: list, resume: str):
        """Неясная угроза — один вопрос на обращение (решение 3.13)."""
        ctx.d.update(danger_tids=tids, resume=resume, danger_checked=True, danger_repeat=False)
        await ctx.say(ctx.t("CHECK_DANGER"), ctx.keys("CHECK_DANGER", "danger"))
        ctx.go("CHECK_DANGER")

    async def m_CHECK_DANGER(self, ctx):
        await self._mark(ctx, "addition")
        if ctx.d.get("danger_repeat"):
            return
        ctx.d["danger_repeat"] = True
        await ctx.repeat(ctx.t("CHECK_DANGER_REPEAT"))

    async def b_danger(self, ctx, v: str):
        if v == "0":
            await self._alarm(ctx, ctx.d.get("danger_tids") or [], ctx.d.get("resume", "list"))
        else:
            await self._resume(ctx)

    # ------------------------------------------------------------------ телефон

    async def _emergency_phone(self, ctx):
        phone = await store.previous_phone(ctx.user["id"])
        ctx.d["known_phone"] = phone
        if phone:
            await ctx.say(ctx.t("EMERGENCY_PHONE_KNOWN", phone=phone), ctx.keys("EMERGENCY_PHONE_KNOWN", "em_phone"))
        else:
            await ctx.say(ctx.t("CRITICAL_PHONE"))
        ctx.go("EMERGENCY_PHONE")
        due = store.now() + settings.minutes(settings.get("emergency_phone_wait_minutes"))
        await store.schedule("emergency_phone", due, session_id=ctx.s["id"])

    async def b_em_phone(self, ctx, v: str):
        if v == "0":
            await self._emergency_register(ctx, phone=ctx.d.get("known_phone", ""))
        else:
            await ctx.say(ctx.t("CRITICAL_PHONE"))
            ctx.go("EMERGENCY_PHONE")

    async def m_EMERGENCY_PHONE(self, ctx):
        phone = normalize_phone(ctx.text)
        await self._mark(ctx, "profile" if phone else "addition")
        if not phone:
            await ctx.say(ctx.t("INVALID_PHONE"), service=True)
            return
        await self._emergency_register(ctx, phone=phone)

    # ------------------------------------------------------------------ регистрация

    async def _danger_topics(self, ctx) -> list[dict]:
        """Темы с угрозой. Угроза без подходящей жалобы становится отдельной проблемой без кода."""
        found = [t for t in self._main_topics(ctx) if t["tid"] in (ctx.d.get("danger_tids") or [])]
        if not found:
            rows = await store.messages(ctx.s["id"], ("description", "answer", "addition", "clarification", "edit"))
            found = [await self._topic_from_text(ctx, " ".join(m["text"] for m in rows if m["text"])[-500:])]
            ctx.d["topics"].append(found[0])
        for t in found:
            if t["kind"] != "complaint":
                t.update(kind="complaint", code=None, regulation=None)
        return found

    async def _emergency_register(self, ctx, phone: str):
        urgent = await self._danger_topics(ctx)
        await self._create_problems(ctx)
        pids = [ctx.d["pids"][t["tid"]] for t in urgent]
        for t, pid in zip(urgent, pids):
            await db.pool().execute("UPDATE problems SET kind = $2, summary_text = CASE WHEN summary_text = '' THEN restatement "
                                    "ELSE summary_text END WHERE id = $1", pid, t["kind"])
            if not phone:
                await store.add_reason(pid, "телефон не указан")
        profile = await self._tag_profile(ctx)
        profile["phone"] = phone
        appeal, packages = await register.register(ctx.s, ctx.d["appeal"], profile, emergency_pids=pids)
        number = appeal_number(appeal["public_sequence"])
        for line in register.preview(packages):
            ctx.note(line)
        key = "EMERGENCY_REGISTERED" if settings.is_working_time() else "EMERGENCY_REGISTERED_OFFHOURS"
        await ctx.say(ctx.t(key, appeal_number=number, work_schedule=settings.get("work_schedule")))
        for t in urgent:
            t["registered"] = True
        ctx.d["emergency_pid"] = pids[0]
        others = self._main_topics(ctx)
        if others and ctx.d.get("resume", "list") != "list":
            await self._resume(ctx)  # угроза нашлась посреди опроса: остальные темы оформляются дальше (02 §1)
        elif others:
            await ctx.say(ctx.t("EMERGENCY_FOLLOWUP"))
            await ctx.say(T("EMERGENCY_OTHER", titles=", ".join(f"«{ctx.own(t, 'title')}»" for t in others)),
                          ctx.keys("EMERGENCY_OTHER", "em_other"))
            ctx.go("EMERGENCY_OTHER")
        else:
            # FOLLOWUP_INPUT по срочной проблеме; выход — «Завершить дополнение» (02 §1, FOLLOWUP_INPUT).
            await ctx.say(ctx.t("EMERGENCY_FOLLOWUP"), ctx.keys("FOLLOWUP", "followup_done"))
            ctx.d["followup"] = {"appeal": ctx.d["appeal"], "pid": pids[0]}
            ctx.go("FOLLOWUP_INPUT")

    async def b_em_other(self, ctx, v: str):
        if v == "0":
            await self._problem_list(ctx)
            return
        await self._cancel_unregistered(ctx)
        await self._start_followup(ctx, ctx.d["emergency_pid"])

    async def m_EMERGENCY_OTHER(self, ctx):
        await self._followup_message(ctx, {"appeal": ctx.d["appeal"], "pid": ctx.d["emergency_pid"]})

    async def _cancel_unregistered(self, ctx):
        for t in self._main_topics(ctx):
            t["removed"] = True
        await db.pool().execute("UPDATE problems SET status = 'removed' WHERE appeal_id = $1 AND final_order IS NULL "
                                "AND status = 'draft'", ctx.d["appeal"])
