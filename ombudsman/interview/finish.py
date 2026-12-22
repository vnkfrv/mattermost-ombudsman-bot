"""Анкета, регистрация, закрытие сессии и меню существующего обращения (V3/02 §1, §5, §7, 03 §3)."""

from .. import db, settings, texts
from . import register, store
from .util import appeal_number, is_refusal, is_unknown, normalize_phone

T = texts.t
FIELDS = ("full_name", "job_title", "workplace", "unit_format", "phone")  # порядок — как в тексте FIELD_NAMES
ASK = (("phone", "PHONE"), ("job_title", "POSITION"), ("workplace", "WORKPLACE"), ("unit_format", "UNIT_FORMAT"))
CLOSED = ("closed", "cancelled", "withdrawn", "removed", "abandoned", "redirected")


class Finish:
    # ------------------------------------------------------------------ анкета жалобы

    async def _tag_profile(self, ctx) -> dict:
        u = await self.chat.user(ctx.user["mm_user_id"])
        name = " ".join(x for x in (u.get("last_name"), u.get("first_name")) if x).strip() or u.get("nickname") or u.get("username", "")
        profile = {"full_name": name, "job_title": (u.get("position") or "").strip(), "workplace": "", "unit_format": "",
                   "phone": "", "sources": {}, "comment": "", "asked": []}
        profile["sources"] = {field: "tag" for field in ("full_name", "job_title") if profile[field]}
        return profile

    async def _profile_next(self, ctx):
        """Спросить первое недостающее поле. Телефон прошлого обращения — только с подтверждением (3.18)."""
        p = ctx.d["profile"]
        if not p["phone"] and "phone_prev" not in p["asked"]:
            p["asked"].append("phone_prev")
            p["phone_prev"] = await store.previous_phone(ctx.user["id"])
            if p["phone_prev"]:
                ctx.d["profile_field"] = "phone"
                await ctx.say(ctx.t("PHONE_PREVIOUS", phone=p["phone_prev"]), ctx.keys("PHONE_PREVIOUS", "phone_prev"))
                ctx.go("PROFILE")
                return
        for field, key in ASK:
            if not p[field]:
                ctx.d["profile_field"] = field
                await ctx.say(ctx.t(key), ctx.keys(key, "profile_value"))
                ctx.go("PROFILE")
                return
        await self._profile_check(ctx)

    async def b_phone_prev(self, ctx, v: str):
        p = ctx.d["profile"]
        if v == "0":
            p["phone"] = p["phone_prev"]
            p["sources"]["phone"] = "previous"
        await self._profile_next(ctx)

    async def b_profile_value(self, ctx, v: str):
        """Значение хранится по-русски, на каком бы языке ни была кнопка."""
        field = ctx.d["profile_field"]
        options = texts.buttons(dict(ASK)[field])
        if field == "unit_format" and int(v) == len(options) - 2:  # «Другое» — предпоследняя кнопка
            await ctx.say(ctx.t("UNIT_FORMAT_OTHER"))
            ctx.go("PROFILE")
            return
        ctx.d["profile"][field] = options[int(v)]
        ctx.d["profile"]["sources"][field] = "entered"
        await self._profile_next(ctx)

    async def m_PROFILE(self, ctx):
        await self._mark(ctx, "profile")
        field, p = ctx.d["profile_field"], ctx.d["profile"]
        if not ctx.text:
            await ctx.repeat()
            return
        value = ctx.text
        if field == "phone":
            value = normalize_phone(ctx.text)
            if not value:
                refused = is_refusal(ctx.text) or is_unknown(ctx.text)
                await ctx.say(ctx.t("PHONE_REQUIRED" if refused else "INVALID_PHONE"), service=True)
                return
        p[field] = value
        p["sources"][field] = "entered"
        await self._profile_next(ctx)

    async def _profile_check(self, ctx):
        p, names = ctx.d["profile"], ctx.buttons("FIELD_NAMES")
        lines = [f"{i}. {name} — {p[field]}" + (f" · {ctx.t('FROM_PROFILE')}" if p["sources"].get(field) == "tag" else "")
                 for i, (field, name) in enumerate(zip(FIELDS, names), 1)]
        await ctx.say(ctx.t("PROFILE_CHECK", profile="\n\n" + "\n".join(lines) + "\n\n"), ctx.keys("PROFILE_CHECK", "profile"))
        ctx.go("PROFILE_CHECK")

    async def b_profile(self, ctx, v: str):
        if v == "0":
            if any(f["scope"] == "pending" for f in await store.files(ctx.s["id"])):
                await self._file_scopes(ctx)  # файл прислали уже на анкете: сначала решить, куда он относится
                return
            await self._register(ctx, profile=ctx.d["profile"])
            return
        listing = "\n".join(f"{i}. {name}" for i, name in enumerate(ctx.buttons("FIELD_NAMES"), 1))
        await ctx.say(ctx.t("ASK_EDIT_PROFILE", numbered_fields="\n\n" + listing))
        ctx.d["profile_comment"] = ""
        ctx.go("PROFILE_EDIT")

    async def m_PROFILE_CHECK(self, ctx):
        await self._mark(ctx, "profile")
        await ctx.repeat()

    async def m_PROFILE_EDIT(self, ctx):
        await self._mark(ctx, "profile")
        p = ctx.d["profile"]
        if ctx.d.get("profile_comment"):
            if ctx.text:
                p["comment"] += ("\n" if p["comment"] else "") + f"{ctx.d['profile_comment']}: {ctx.text}"
                ctx.d["profile_comment"] = ""
                await self._profile_check(ctx)
            return
        if not ctx.text.isdigit() or not 1 <= int(ctx.text) <= len(FIELDS):
            await ctx.say(ctx.t("INVALID_ITEM_NUMBER"), service=True)
            return
        field = FIELDS[int(ctx.text) - 1]
        if p["sources"].get(field) == "tag":
            ctx.d["profile_comment"] = texts.buttons("FIELD_NAMES")[int(ctx.text) - 1]
            await ctx.say(ctx.t("PROFILE_INACCURACY"))
            return
        p[field] = ""
        p["sources"].pop(field, None)
        await self._profile_next(ctx)

    # ------------------------------------------------------------------ регистрация

    async def _register(self, ctx, profile: dict):
        appeal, packages = await register.register(ctx.s, ctx.d["appeal"], profile)
        number = appeal_number(appeal["public_sequence"])
        for line in register.preview(packages):
            ctx.note(line)
        # По БД, а не по пакетам: повтор «Данные верны» после сбоя пакетов уже не строит (T84).
        kinds = {p["kind"] for p in await store.problems(ctx.d["appeal"])
                 if p["final_order"] is not None and p["status"] != "cancelled" and p["emergency_registered_at"] is None}
        if kinds == {"thanks"}:
            text = ctx.t("THANKS_SENT")
        elif kinds == {"suggestion"}:
            text = ctx.t("SUGGESTION_SENT")
        elif kinds == {"question"}:
            text = ctx.t("INFO_FORWARDED" if ctx.d.get("clarified") else "INFO_NO_ANSWER", appeal_number=number)
        else:
            text = ctx.t("REGISTERED", appeal_number=number)
        await ctx.say(text)
        await self._close(ctx)

    async def _close(self, ctx):
        ctx.s["closed_at"] = store.now()
        ctx.go("CLOSED")

    async def _abandon(self, ctx):
        """48 часов без ответа: незавершённое не передаётся, черновик остаётся в архиве (03 §3)."""
        quiet = ctx.state in ("FOLLOWUP_INPUT", "EMERGENCY_OTHER", "RECENT", "RECENT_LIST", "RECENT_ACTION", "CHOOSE_PROBLEM",
                              "WITHDRAW_CONFIRM")
        await ctx.drop_keyboard(suffix="\n\n" + ctx.t("BUTTONS_EXPIRED"))
        if ctx.d.get("appeal"):
            await db.pool().execute("UPDATE problems SET status = 'abandoned' WHERE appeal_id = $1 AND final_order IS NULL "
                                    "AND status IN ('draft', 'confirmed', 'cancelled')", ctx.d["appeal"])
        if not quiet:
            await ctx.say(ctx.t("DRAFT_STOPPED"))
        ctx.s["abandoned_at"] = store.now()
        await self._close(ctx)
        ctx.go("ABANDONED")

    # ------------------------------------------------------------------ существующее обращение

    async def b_pick_appeal(self, ctx, appeal_id: str):
        await self._appeal_menu(ctx, appeal_id)

    async def _appeal_menu(self, ctx, appeal_id: str):
        """«Дополнить» и «Отозвать» — только при незакрытых проблемах, статус — для всех переданных (A3-24)."""
        ctx.d["recent_appeal"] = appeal_id
        status, add, withdraw = ctx.keys("RECENT_ACTION", "recent_action")
        keys = [status] + ([add, withdraw] if await self._open_problems(appeal_id) else [])
        await ctx.say(T("RECENT_ACTION", appeal_number=await self._appeal_no(appeal_id)), keys)
        ctx.go("RECENT_ACTION")

    async def _appeal_no(self, appeal_id) -> str:
        return appeal_number(await db.pool().fetchval("SELECT public_sequence FROM appeals WHERE id = $1", appeal_id))

    async def _open_problems(self, appeal_id) -> list[dict]:
        return [p for p in await store.problems(appeal_id) if p["final_order"] is not None and p["status"] not in CLOSED]

    async def b_recent_action(self, ctx, v: str):
        appeal_id = ctx.d["recent_appeal"]
        ctx.d["recent_mode"] = {"0": "status", "1": "followup", "2": "withdraw"}[v]
        if v == "2":
            await ctx.say(T("WITHDRAW_CONFIRM", appeal_number=await self._appeal_no(appeal_id)),
                          ctx.keys("WITHDRAW_CONFIRM", "withdraw"))
            ctx.go("WITHDRAW_CONFIRM")
            return
        problems = await self._open_problems(appeal_id) if v == "1" else [
            p for p in await store.problems(appeal_id) if p["final_order"] is not None and p["status"] not in CLOSED[1:]]
        if not problems:
            await ctx.say(T("STALE_ACTION"))
            await self._close(ctx)
        elif len(problems) == 1:
            await self.b_recent_problem(ctx, str(problems[0]["id"]))
        else:
            await ctx.say(T("CHOOSE_PROBLEM"), [ctx.key(f"{p['final_order']}. {p['title']}"[:60], "recent_problem", p["id"])
                                               for p in problems])
            ctx.go("CHOOSE_PROBLEM")

    async def b_recent_problem(self, ctx, pid: str):
        if ctx.d["recent_mode"] == "followup":
            await self._start_followup(ctx, pid)
            return
        p = await store.problem(pid)
        last = await db.pool().fetchval("SELECT max(requested_at) FROM status_requests WHERE problem_id = $1", pid)
        if last and store.now() - last < settings.hours(settings.get("status_request_cooldown_hours")):
            await ctx.say(T("STATUS_ALREADY", date=f"{await self._local(ctx, last):%d.%m.%Y %H:%M}"))
        else:
            await db.pool().execute("INSERT INTO status_requests(problem_id, user_id) VALUES ($1, $2)", pid, ctx.user["id"])
            number = await register.problem_number(pid)
            event = await register.queue_event(
                p["appeal_id"], "STATUS_REQUEST", [pid], {"text": T("STATUS_REQUEST_POST", problem_number=number)},
                hub={"kind": "STATUS_REQUEST_HUB", "text": T("STATUS_REQUEST_HUB", problem_number=number)})
            ctx.note(f"Пост STATUS_REQUEST → {', '.join(event['recipients'])}, ветка обращения {event['appeal']}")
            await ctx.say(T("STATUS_REQUESTED"))
        await self._close(ctx)

    # ------------------------------------------------------------------ дополнение после регистрации

    async def _start_followup(self, ctx, pid):
        p = await store.problem(pid)
        ctx.d["followup"] = {"appeal": str(p["appeal_id"]), "pid": str(pid)}
        label = ctx.t("PROBLEM_LABEL", n=p["final_order"], title=ctx.own(p, "title"))
        await ctx.say(ctx.t("FOLLOWUP", problem_label=label), ctx.keys("FOLLOWUP", "followup_done"))
        ctx.go("FOLLOWUP_INPUT")

    async def m_FOLLOWUP_INPUT(self, ctx):
        await self._followup_message(ctx, ctx.d["followup"])

    async def _followup_message(self, ctx, follow: dict):
        """Каждое сообщение сразу уходит отдельной репликой в ветку проблемы (A3-10)."""
        files = await self._mark(ctx, "followup", problem_id=follow["pid"], appeal_id=follow["appeal"])
        if not ctx.text and not files:
            return
        await db.pool().execute("UPDATE messages SET appeal_id = $2 WHERE id = $1", ctx.msg_id, follow["appeal"])
        text = f"({T('VOICE_MARK')}) {ctx.text}" if ctx.source == "voice_transcription" else ctx.text
        event = await self._followup_post(follow["appeal"], follow["pid"], text, [f["name"] for f in files], ctx.msg_id)
        ctx.note(f"Дополнение → {', '.join(event['recipients'])}, ветка {event['appeal']}: «{ctx.text[:80]}»")

    async def _followup_post(self, appeal_id, pid, text: str, files: list, message_id) -> dict:
        number = await register.problem_number(pid)
        return await register.queue_event(appeal_id, "FOLLOWUP", [pid], {
            "text": T("FOLLOWUP_POST", problem_number=number, text=text), "files": files, "message_id": str(message_id)})

    async def b_followup_done(self, ctx, v: str):
        await ctx.say(ctx.t("FOLLOWUP_FINISHED"))
        await self._close(ctx)

    # ------------------------------------------------------------------ отзыв

    async def b_withdraw(self, ctx, v: str):
        appeal_id = ctx.d["recent_appeal"]
        if v == "0":
            pids = [str(p["id"]) for p in await self._open_problems(appeal_id)]
            async with db.pool().acquire() as conn, conn.transaction():
                wid = await conn.fetchval("INSERT INTO withdrawals(appeal_id, author_id) VALUES ($1, $2) RETURNING id",
                                          appeal_id, ctx.user["id"])
                await conn.execute("UPDATE problems SET status = 'withdrawn' WHERE id = ANY($1)", pids)
                await conn.executemany("INSERT INTO withdrawal_items(withdrawal_id, problem_id) VALUES ($1, $2)",
                                       [(wid, p) for p in pids])
            event = await register.queue_event(appeal_id, "WITHDRAWN", pids, {"text": T("WITHDRAWN_POST")})
            ctx.note(f"Отзыв: проблем {len(pids)} → withdrawn; пост → {', '.join(event['recipients'])}")
            await ctx.say(T("WITHDRAW_DONE", appeal_number=await self._appeal_no(appeal_id)))
        else:
            await ctx.say(T("WITHDRAW_KEPT"))
        await self._close(ctx)

    async def m_RECENT_ACTION(self, ctx):
        """Текст в меню существующего обращения — снова вопрос «существующее или новое»."""
        await self.m_RECENT(ctx)

    m_CHOOSE_PROBLEM = m_WITHDRAW_CONFIRM = m_RECENT_LIST = m_RECENT_ACTION
