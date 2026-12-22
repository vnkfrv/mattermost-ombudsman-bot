"""
Сценарий приёма обращения в ЛС с call_center_bot (V3/02 §1–8, решения 3.x): вход событий,
состояние сессии, начало диалога, описание и первичный разбор. Остальные шаги — в соседних модулях:
emergency (угроза), topics (список проблем), questions (опрос и уточнения), cards (карточки),
finish (анкета, регистрация, существующее обращение), edits (правка и удаление постов).

Состояние хранится в sessions (state, state_version, data). Каждое событие — сообщение, нажатие
кнопки или таймер — обрабатывается под блокировкой пользователя и сохраняется. Кнопки несут сессию
и версию состояния: старое нажатие не меняет состояние. Одновременно на экране одна клавиатура.
Сбой посреди события не портит черновик: кнопки возвращаются, после перезапуска работа продолжается.
"""

import asyncio
from zoneinfo import ZoneInfo

from .. import catalog as catalog_mod
from .. import db, settings, texts
from ..ai import prompts, validate
from ..ai.client import Conversation
from ..config import APPEAL_FILES_MAX_MB, FILE_MAX_MB, FILES_PER_APPEAL, FILES_PER_PROBLEM, TEST_MODE, log
from . import language, store
from .cards import Cards
from .edits import Edits
from .emergency import Emergency
from .filecheck import is_dangerous
from .finish import Finish
from .questions import Questions, asks_for_file
from .topics import Topics
from .util import appeal_number, is_greeting_only, is_hello, normalize_phone, wants_anonymity, word_count

T = texts.t
VOICE_MIMES = ("audio/ogg;x-purpose=voice", "video/mp4;x-purpose=video-note")
PURPOSES = ("description", "answer", "addition", "clarification", "edit")
DESCRIPTION_STATES = ("GREETING", "RECENT", "DESCRIPTION", "DESCRIPTION_CHECK", "EMERGENCY_DESCRIPTION")
QUIET_STATES = ("FOLLOWUP_INPUT", "EMERGENCY_OTHER", "RECENT", "RECENT_LIST", "RECENT_ACTION", "CHOOSE_PROBLEM",
                "WITHDRAW_CONFIRM")
CARD_STATES = ("SUMMARY", "WITHDRAW_CHECK", "CARD_ADDITION", "CANCEL_ONLY")
DRAFT_TIMERS = ("draft_warning_1", "draft_warning_2", "draft_timeout")
WAIT_NOTICE_SEC = 5


def voice_kind(mime: str) -> str:
    """voice — голосовое или видеокружок форка Tag, их расшифровывает сервер; audio — запись, текста
    которой не будет: обычное аудио и зашифрованное голосовое (x-purpose=voice-e2ee)."""
    m = mime.replace(" ", "").lower()
    if m in VOICE_MIMES:
        return "voice"
    return "audio" if m.startswith("audio/") or "x-purpose=" in m else ""


class S:
    """Контекст одного события: сессия, её данные и отправка сообщений."""

    def __init__(self, engine, user: dict, session: dict):
        self.e = engine
        self.user = user
        self.s = session
        self.d = session["data"]
        self.notes: list[str] = []
        self.ver = session["state_version"] + 1
        self.bumped = False
        self.last: tuple | None = None  # (post_id, текст, кнопки) последнего сообщения бота в этом событии
        self.msg_id = None
        self.text = ""
        self.file_ids: list[str] = []
        self.source = "typed"

    @property
    def channel(self) -> str:
        return self.s["dm_channel_id"]

    @property
    def state(self) -> str:
        return self.s["state"]

    def go(self, state: str):
        if TEST_MODE and state != self.s["state"]:
            self.notes.append(f"Состояние: {self.s['state']} → {state}")
        self.s["state"] = state
        self.bumped = True

    def note(self, line: str):
        if TEST_MODE:
            self.notes.append(line)

    # ---- тексты на языке сотрудника

    def t(self, key: str, **kw) -> str:
        return language.text(self.d.get("tr"), key, **kw)

    def buttons(self, key: str) -> list[str]:
        return language.buttons(self.d.get("tr"), key)

    def own(self, row: dict, field: str) -> str:
        """Поле темы или проблемы на языке сотрудника; для русского и без перевода — исходное."""
        return (row.get(field + "_user") if self.s["language"] != language.RU else "") or row.get(field) or ""

    # ---- сообщения

    def key(self, label: str, action: str, value="", style: str = "") -> dict:
        k = {"label": label, "lbl": label[:60], "action": action, "sid": str(self.s["id"]), "ver": str(self.ver),
             "v": str(value)}
        if style:
            k["style"] = style
        return k

    def keys(self, key: str, action: str) -> list[dict]:
        """Кнопки из каталога текстов по порядку; значение — номер кнопки."""
        return [self.key(b, action, i) for i, b in enumerate(self.buttons(key))]

    async def say(self, text: str, keys: list | None = None, service: bool = False) -> str:
        """Сообщение бота. С кнопками — становится текущей клавиатурой. service — реплика между делом:
        вопрос, к которому сотрудник вернётся, она не заменяет."""
        if keys:
            await self.drop_keyboard()
        if not service:
            self.d["last_text"] = text
        shown = self._with_notes(text)
        post_id = await self.e.chat.send(self.channel, shown, keys)
        self.last = (post_id, shown, keys)
        await store.add_message(self.s["id"], "out", shown, post_id)
        if keys:
            self.d["kbd"] = {"post": post_id, "text": shown, "raw": text, "keys": keys, "ver": self.ver}
            self.bumped = True
        return post_id

    async def greet(self, key: str):
        """Приветствие с красной кнопкой: она живёт до первого сообщения с описанием (решение 3.12)."""
        await self.say(T(key), [self.key(T("EMERGENCY_BUTTON"), "emergency", style="danger")])
        self.d["greet"] = {**self.d["kbd"], "locked": T(key + "_LOCKED")}
        self.d["kbd"] = None

    async def edit(self, post_id: str, text: str, keys: list | None = None):
        await self.e.chat.edit(post_id, text, keys)
        await store.set_post_text(post_id, text)

    async def drop_keyboard(self, suffix: str = "", stale_only: bool = False):
        for name in ("kbd", "greet"):
            kbd = self.d.get(name)
            if kbd and not (stale_only and kbd["ver"] == self.ver):
                self.d[name] = None
                await self.edit(kbd["post"], kbd.get("locked", kbd["text"]) + suffix)

    async def repeat(self, text: str = ""):
        """Повтор последнего вопроса с теми же кнопками отдельным сообщением."""
        kbd = self.d.get("kbd")
        if kbd:
            await self.say(text or kbd["raw"], [dict(k, ver=str(self.ver)) for k in kbd["keys"]])
        elif self.d.get("last_text"):
            await self.say(self.d["last_text"])

    def _with_notes(self, text: str) -> str:
        if not self.notes:
            return text
        quote = "\n".join(("> 🧪 " if i == 0 else "> ") + n for i, n in enumerate(self.notes))
        self.notes = []
        return f"{text}\n\n{quote}"

    async def flush_notes(self):
        """Записи, появившиеся после последнего сообщения, дописываются к нему же."""
        if not self.notes:
            return
        if self.last is None:
            await self.say("Служебные записи тестового режима.", service=True)
            return
        post_id, text, keys = self.last
        text = self._with_notes(text)
        await self.edit(post_id, text, keys)
        self.last = (post_id, text, keys)
        for name in ("kbd", "greet"):
            if (self.d.get(name) or {}).get("post") == post_id:
                self.d[name]["text"] = text


class Known:
    """Сообщения обращения для модели: постоянные id m1, m2…, тексты и те, что ещё не передавались."""

    def __init__(self):
        self.ids: dict[str, str] = {}
        self.texts: dict[str, str] = {}
        self.times: dict[str, object] = {}
        self.new: list[dict] = []


class Interview(Topics, Emergency, Questions, Cards, Finish, Edits):
    def __init__(self, chat, gateway):
        self.chat = chat
        self.gateway = gateway
        self._locks: dict[str, asyncio.Lock] = {}
        self._active: dict[str, int] = {}
        self._snaps: dict[str, dict] = {}

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    # ------------------------------------------------------------------ вход событий

    async def on_message(self, mm_user_id: str, channel_id: str, post_id: str, text: str, file_ids: list,
                         username: str = ""):
        late = bool(self._active.get(mm_user_id))  # бот ещё занят прошлым событием: новый вопрос сотрудник не видел
        async with self._lock(mm_user_id):
            user = await store.user(mm_user_id, username)
            if user.get("disabled_at"):
                return
            if await store.known_post(post_id):
                log.info("Повтор события по посту %s — пропущено", post_id)
                return
            limit = int(settings.get("max_messages_per_hour") or 0)
            if limit and await store.messages_last_hour(user["id"]) >= limit:
                await self.chat.send(channel_id, T("LIMIT_MESSAGES"))
                return
            text, source, voice = await self._voice(text or "", file_ids or [])
            session = await store.active_session(user["id"])
            if session is None:
                state = "RECENT" if await store.recent_appeals(user["id"]) else "GREETING"
                session = await store.new_session(user["id"], channel_id, state, settings.word_threshold(),
                                                  {"kbd": None, "greet": None})
            msg_id = await store.add_message(session["id"], "in", text, post_id, file_ids, purpose="pending",
                                             voice_file_id=voice, text_source=source)
            if msg_id is None:
                return
            await self._handle(user, session, {"id": msg_id, "text": text, "file_ids": list(file_ids or []),
                                               "text_source": source, "voice_file_id": voice}, late)

    async def _handle(self, user: dict, session: dict, msg: dict, late: bool = False):
        ctx = S(self, user, session)
        ctx.msg_id, ctx.text, ctx.file_ids, ctx.source = msg["id"], msg["text"].strip(), msg["file_ids"], msg["text_source"]
        mute = bool(msg["voice_file_id"]) and msg["text_source"] != "voice_transcription"
        async with self._event(ctx):
            await self._dispatch(ctx, late, mute)
            await store.settle(ctx.msg_id)

    async def _dispatch(self, ctx: S, late: bool, mute: bool):
        if mute and not ctx.text and not await self._file_expected(ctx):
            await ctx.say(ctx.t("VOICE_NO_TEXT"), service=True)
            await self._mark(ctx, "voice")
            return
        limit = int(settings.get("max_description_chars") or 0)
        if limit and len(ctx.text) > limit:
            # Предел одного сообщения (05 §2): не принимаем, просим сократить или разделить.
            await store.set_purpose(ctx.msg_id, "rejected")
            await ctx.say(ctx.t("DESCRIPTION_TOO_LONG", limit=limit), service=True)
            return
        if late and ctx.state not in DESCRIPTION_STATES + QUIET_STATES + CARD_STATES \
                and not (ctx.state == "EMERGENCY_PHONE" and normalize_phone(ctx.text)):
            # Писал до того, как увидел новый вопрос: это дополнение, его учтёт ближайшая проверка (02 §1, T92).
            await self._mark(ctx, "addition")
            await ctx.say(ctx.t("DESCRIPTION_APPENDED"), service=True)
            return
        if is_hello(ctx.text) and not ctx.file_ids and ctx.state not in QUIET_STATES + ("GREETING", "DESCRIPTION"):
            await ctx.say(ctx.t("DRAFT_CONTINUE"), service=True)
            await ctx.repeat()
            return
        if wants_anonymity(ctx.text) and ctx.state in ("DESCRIPTION", "DESCRIPTION_CHECK", "GREETING"):
            phone = settings.get("hotline_phone")
            await ctx.say(T("ANONYMITY", hotline_phone=phone) if phone else T("ANONYMITY_NO_PHONE"), service=True)
        await getattr(self, "m_" + ctx.state)(ctx)

    async def on_button(self, mm_user_id: str, channel_id: str, post_id: str, context: dict) -> dict:
        async with self._lock(mm_user_id):
            user = await store.user(mm_user_id)
            session = await store.session_by_id(context.get("sid"))
            if not session or session["user_id"] != user["id"]:
                return {"update": {"props": {"attachments": []}}}
            ctx = S(self, user, session)
            name = next((n for n in ("kbd", "greet") if (ctx.d.get(n) or {}).get("post") == post_id), None)
            if session["closed_at"] or name is None or str(session["state_version"]) != context.get("ver"):
                await self._stale(ctx, post_id)
                return {}
            async with self._event(ctx):
                kbd = ctx.d[name]
                ctx.d[name] = None
                chosen = context.get("lbl") or context.get("v") or ""
                await store.add_message(session["id"], "in", chosen, None, purpose="choice")
                await ctx.edit(post_id, f"{kbd['text']}\n\n*✓ {chosen}*")
                await getattr(self, "b_" + context["action"])(ctx, context.get("v", ""))
            return {}

    async def _stale(self, ctx: S, post_id: str):
        """Нажата старая кнопка: снять её, состояние не менять."""
        text = await store.post_text(post_id)
        expired = ctx.s["abandoned_at"] is not None
        if text:
            note = "\n\n" + ctx.t("BUTTONS_EXPIRED")
            await ctx.edit(post_id, text + (note if expired and note not in text else ""))
        if not expired:
            await ctx.say(ctx.t("STALE_ACTION"), service=True)

    async def on_timer(self, timer: dict):
        session = await store.session_by_id(timer["session_id"])
        user = dict(await db.pool().fetchrow("SELECT * FROM users WHERE id = $1", session["user_id"]))
        async with self._lock(user["mm_user_id"]):
            session = await store.session_by_id(timer["session_id"])
            if not await store.timer_is_due(timer["id"]):
                return  # пока ждали очереди, сотрудник ответил и срок перенесён
            if not session["closed_at"]:
                ctx = S(self, user, session)
                try:
                    async with self._event(ctx, touch=False):
                        await self._fire(ctx, timer["kind"])
                except Exception:
                    await store.timer_retry(timer["id"])
                    raise
            await store.timer_done(timer["id"], timer["due_at"])

    async def _fire(self, ctx: S, kind: str):
        if kind == "draft_warning_1":
            await ctx.say(ctx.t("DRAFT_WARNING"), service=True)
        elif kind == "draft_warning_2":
            left = max(1, int(settings.get("draft_timeout_hours")) - int(settings.get("draft_warning_hours")[-1]))
            await ctx.say(ctx.t("DRAFT_LAST_WARNING", hours=left), service=True)
        elif kind == "draft_timeout":
            await self._abandon(ctx)
        elif kind == "emergency_phone" and ctx.state == "EMERGENCY_PHONE":
            ctx.note("Телефон не получен за emergency_phone_wait_minutes — регистрация без телефона")
            await self._emergency_register(ctx, phone="")

    def _event(self, ctx: S, touch: bool = True):
        return _Event(self, ctx, touch)

    async def _finish(self, ctx: S, touch: bool = True):
        if ctx.bumped:
            await ctx.drop_keyboard(stale_only=True)  # состояние сменилось — прежние кнопки сняты (T78)
        await ctx.flush_notes()
        s = ctx.s
        if ctx.bumped:
            s["state_version"] = ctx.ver
        if touch:
            s["last_activity_at"] = store.now()
        await store.save_session(s)
        # Сроки снимаются только вместе с сохранённым состоянием: сбой регистрации не должен оставить
        # экстренное обращение без таймера (T66, T91).
        if s["state"] != "EMERGENCY_PHONE":
            await store.cancel_timers(s["id"], ("emergency_phone",))
        if s["closed_at"]:
            await store.cancel_timers(s["id"], DRAFT_TIMERS)
        elif touch or ctx.bumped:
            await self._draft_timers(s)

    async def _draft_timers(self, s: dict):
        base = s["last_activity_at"]
        await store.schedule("draft_timeout", base + settings.hours(settings.get("draft_timeout_hours")), session_id=s["id"])
        if s["state"] in QUIET_STATES:
            # После регистрации и в меню существующего обращения — только тихое закрытие сессии.
            await store.cancel_timers(s["id"], DRAFT_TIMERS[:2])
            return
        for kind, hours in zip(DRAFT_TIMERS, settings.get("draft_warning_hours") or [24, 44]):
            await store.schedule(kind, base + settings.hours(hours), session_id=s["id"])

    # ------------------------------------------------------------------ сбой и перезапуск

    async def _restore(self, session_id):
        """Событие не доведено до конца: состояние в БД прежнее, вернуть его кнопки."""
        session = await store.session_by_id(session_id)
        for name in ("kbd", "greet"):
            kbd = session["data"].get(name)
            if kbd and not session["closed_at"]:
                await self.chat.edit(kbd["post"], kbd["text"], kbd["keys"])
                await store.set_post_text(kbd["post"], kbd["text"])
        await store.clear_busy(session_id)

    async def recover(self):
        """После перезапуска или обрыва связи: вернуть кнопки прерванных событий и дочитать сообщения."""
        for s in await store.open_sessions():
            try:
                async with self._lock(s["mm_user_id"]):
                    session = await store.session_by_id(s["id"])
                    if session["busy_since"]:
                        await self._restore(s["id"])
                        user = await store.user(s["mm_user_id"])
                        for msg in await store.pending_messages(s["id"]):
                            session = await store.session_by_id(s["id"])
                            if not session["closed_at"]:
                                await self._handle(user, session, msg)
                await self._catch_up(s)
            except Exception as e:  # noqa: BLE001 — сбой одного диалога не мешает остальным
                log.error("Не удалось восстановить диалог %s: %s", s["id"], e)

    async def _catch_up(self, s: dict):
        since = int(s["last_activity_at"].timestamp() * 1000) - 60_000
        for post in await self.chat.posts_since(s["dm_channel_id"], since):
            if post.get("user_id") != s["mm_user_id"] or post.get("type"):
                continue
            if await store.known_post(post["id"]):
                if post.get("delete_at"):
                    await self.on_post_deleted(post["user_id"], post["channel_id"], post["id"])
                elif post.get("edit_at"):
                    await self.on_post_edited(post["user_id"], post["channel_id"], post["id"], post.get("message") or "")
            elif not post.get("delete_at") and post.get("create_at", 0) >= since:
                await self.on_message(post["user_id"], post["channel_id"], post["id"], post.get("message") or "",
                                      post.get("file_ids") or [])

    # ------------------------------------------------------------------ голосовые и файлы

    async def _voice(self, text: str, file_ids: list) -> tuple[str, str, str | None]:
        """(текст, источник текста, id записи). Для записи без расшифровки источник остаётся typed."""
        mute = None
        for fid in file_ids:
            kind = voice_kind((await self.chat.file_info(fid) or {}).get("mime_type") or "")
            if kind == "voice" and settings.get("voice_transcription"):
                spoken = await self.chat.transcribe(fid)
                if spoken:
                    return (text + "\n" if text else "") + spoken, "voice_transcription", fid
            mute = mute or (fid if kind else None)
        return text, "typed", mute

    async def _file_expected(self, ctx: S) -> bool:
        if ctx.state in ("STANDARD_QUESTIONS", "ADDITIONAL_QUESTIONS"):
            return asks_for_file(await store.instance(ctx.d["current"]))
        return ctx.state in ("FILES_EDIT", "FOLLOWUP_INPUT", "EMERGENCY_OTHER")

    async def _mark(self, ctx: S, purpose: str, problem_id=None, appeal_id=None) -> list[dict]:
        """Назначение сообщения и приём его файлов. Возвращает принятые файлы."""
        if ctx.msg_id:
            await store.set_purpose(ctx.msg_id, purpose)
        accepted = []
        for fid in ctx.file_ids:
            f = await self._add_file(ctx, fid, problem_id, appeal_id)
            if f:
                accepted.append(f)
        return accepted

    async def _add_file(self, ctx: S, mm_file_id: str, problem_id=None, appeal_id=None) -> dict | None:
        info = await self.chat.file_info(mm_file_id) or {}
        name, size = info.get("name") or "файл", int(info.get("size") or 0)
        active = [f for f in await store.files(ctx.s["id"]) if f["mm_file_id"] != mm_file_id]
        reason = ""
        if not info:
            reason = ctx.t("FILE_REASON_CHECK")
        elif size > FILE_MAX_MB * 1024 * 1024:
            reason = ctx.t("FILE_REASON_SIZE", limit=FILE_MAX_MB)
        elif sum(f["size"] for f in active) + size > APPEAL_FILES_MAX_MB * 1024 * 1024:
            reason = ctx.t("FILE_REASON_TOTAL", limit=APPEAL_FILES_MAX_MB)
        elif is_dangerous(name, info.get("mime_type") or ""):
            reason = ctx.t("FILE_REASON_TYPE")
        else:
            head = await self.chat.file_head(mm_file_id)
            if head is None:
                reason = ctx.t("FILE_REASON_CHECK")
            elif is_dangerous(name, "", head):
                reason = ctx.t("FILE_REASON_TYPE")
        if reason:
            await ctx.say(ctx.t("FILE_BLOCKED", filename=name, reason=reason), service=True)
            return None
        for limit, used in ((FILES_PER_APPEAL, len(active)),
                            (FILES_PER_PROBLEM, len([f for f in await store.problem_files(problem_id)
                                                     if f["mm_file_id"] != mm_file_id]) if problem_id else 0)):
            if used >= limit:
                await ctx.say(ctx.t("FILE_LIMIT", limit=limit), service=True)
                return None
        fid = await store.add_file(ctx.s["id"], mm_file_id, name, info.get("mime_type") or "", size, ctx.msg_id,
                                   problem_id=problem_id, appeal_id=appeal_id or ctx.d.get("appeal"))
        return {"id": str(fid), "name": name}

    async def _tz(self, ctx: S) -> tuple[str, str]:
        """Часовой пояс сотрудника и откуда он взят (05: default_timezone — только запасной)."""
        if not ctx.d.get("tz"):
            zone = (await self.chat.user(ctx.user["mm_user_id"])).get("timezone") or {}
            name = zone.get("automaticTimezone") if zone.get("useAutomaticTimezone") in (True, "true") else zone.get("manualTimezone")
            try:
                ZoneInfo(name or "")
                ctx.d["tz"] = [name, "tag"]
            except (KeyError, ValueError, OSError):
                ctx.d["tz"] = [str(settings.get("default_timezone")), "default"]
        return ctx.d["tz"][0], ctx.d["tz"][1]

    async def _local(self, ctx: S, moment):
        return moment.astimezone(ZoneInfo((await self._tz(ctx))[0]))

    # ------------------------------------------------------------------ начало и описание

    async def m_GREETING(self, ctx: S):
        if word_count(ctx.text) and not is_greeting_only(ctx.text):
            await self._mark(ctx, "description")
            await self._after_description(ctx, first=True, greeting=T("GREETING_WITH_TEXT"))
            return
        await self._mark(ctx, "greeting")
        await ctx.greet("GREETING")
        ctx.go("DESCRIPTION")

    async def m_RECENT(self, ctx: S):
        if word_count(ctx.text) and not is_greeting_only(ctx.text):
            await self._mark(ctx, "description")
            ctx.d["pending_description"] = True
        else:
            await self._mark(ctx, "greeting")
        await ctx.say(T("RECENT"), ctx.keys("RECENT", "recent"))
        ctx.go("RECENT")

    async def b_recent(self, ctx: S, v: str):
        if v == "1":
            limit = int(settings.get("max_appeals_per_day") or 0)
            if limit and await store.appeals_today(ctx.user["id"], str(settings.get("default_timezone"))) >= limit:
                await ctx.say(T("LIMIT_APPEALS", limit=limit))
                await self._close(ctx)
            elif ctx.d.pop("pending_description", False):
                await self._after_description(ctx, first=True)
            else:
                await ctx.greet("NEW_START")
                ctx.go("DESCRIPTION")
            return
        keys = [ctx.key(f"{appeal_number(a['public_sequence'])} · {await self._local(ctx, a['registered_at']):%d.%m}",
                        "pick_appeal", a["id"]) for a in await store.recent_appeals(ctx.user["id"])]
        await ctx.say(T("RECENT_LIST"), keys)
        ctx.go("RECENT_LIST")

    async def m_DESCRIPTION(self, ctx: S):
        if not word_count(ctx.text) or is_greeting_only(ctx.text):
            await self._mark(ctx, "greeting")
            await ctx.say(T("DESCRIPTION_EMPTY"), service=True)
            return
        await self._mark(ctx, "description")
        await self._after_description(ctx, first=True)

    async def m_DESCRIPTION_CHECK(self, ctx: S):
        await self._mark(ctx, "description")
        await self._after_description(ctx, first=False)

    async def _count_words(self, ctx: S) -> int:
        return word_count("\n".join(m["text"] for m in await store.messages(ctx.s["id"], ("description",))))

    async def _after_description(self, ctx: S, first: bool, greeting: str = ""):
        words, before, x = await self._count_words(ctx), ctx.s["word_count"], ctx.s["threshold"]
        ctx.s["word_count"] = words
        if not words:
            await ctx.say(T("DESCRIPTION_EMPTY"))
            ctx.go("DESCRIPTION")
            return
        same_range = not first and before and (before < x) == (words < x)
        body = T("DESCRIPTION_APPENDED" if same_range else "DESCRIPTION_SHORT" if words < x else "DESCRIPTION_DETAILED")
        ctx.note(f"Слов в описании: {words}, порог {x}")
        await ctx.say((greeting + "\n\n" if greeting else "") + body + "\n\n" + T("DESCRIPTION_HINT"),
                      [ctx.key(T("DESCRIPTION_DONE"), "done")])
        ctx.go("DESCRIPTION_CHECK")

    async def b_done(self, ctx: S, v: str):
        ctx.go("ANALYSIS")
        await self._analysis(ctx, emergency=False)

    async def b_emergency(self, ctx: S, v: str):
        ctx.s["entry_mode"] = "emergency"
        await ctx.say(T("EMERGENCY_START"))
        ctx.go("EMERGENCY_DESCRIPTION")

    async def m_EMERGENCY_DESCRIPTION(self, ctx: S):
        await self._mark(ctx, "description")
        if not word_count(ctx.text):
            await ctx.say(T("DESCRIPTION_EMPTY"), service=True)
            return
        ctx.go("EMERGENCY_ANALYSIS")
        await self._analysis(ctx, emergency=True)

    # ------------------------------------------------------------------ ИИ

    async def _snapshot(self, ctx: S) -> dict:
        if not ctx.s["catalog_version_id"]:
            async with db.pool().acquire() as conn:
                latest = await catalog_mod.latest_version(conn)
            if not latest:
                raise RuntimeError("каталог не загружен (tools/load_catalog.py)")
            ctx.s["catalog_version_id"] = latest[0]
        key = str(ctx.s["catalog_version_id"])
        if key not in self._snaps:
            self._snaps[key] = await db.pool().fetchval("SELECT snapshot FROM catalog_versions WHERE id = $1",
                                                        ctx.s["catalog_version_id"])
        return self._snaps[key]

    async def _ai(self, ctx: S, stage: str, prompt: str, check):
        """check(ответ, final) — проверка схемы этапа. None — резервный путь."""
        conv = Conversation(self.gateway, ctx.s["id"])
        await self.chat.typing(ctx.channel)
        task = asyncio.create_task(conv.ask(stage, prompt, check, prompts.SYSTEM,
                                            prompts.catalog_message(await self._snapshot(ctx)),
                                            state_summary=await self._state_summary(ctx)))
        try:
            if stage == "analysis" and not (await asyncio.wait({task}, timeout=WAIT_NOTICE_SEC))[0]:
                await ctx.say(T("ANALYSIS_WAIT"), service=True)
            result = await task
        finally:
            task.cancel()
        ctx.note(f"ИИ, этап {stage}: {'ответ принят' if result else 'ответа нет, резервный путь'}; "
                 f"сообщений в чате ИИ: {await conv.message_count()}")
        return result

    async def _state_summary(self, ctx: S) -> str:
        """Итог для сокращённой истории: список проблем и найденные ответы (07, «Корпоративный ИИ-шлюз»)."""
        pids, lines = ctx.d.get("pids") or {}, []
        for t in ctx.d.get("topics") or []:
            if t.get("removed"):
                continue
            lines.append(f"{t['tid']}: {t.get('code') or 'без кода'} — {t['restatement'] or t['title']}")
            if t["tid"] in pids:
                lines += [f"  {i['prompt_snapshot']} — {i['value'] or i['state']}" for i in await store.instances(pids[t["tid"]])
                          if i["state"] in ("answered", "unknown", "refused")]
        return "\n".join(lines)

    async def _messages(self, ctx: S) -> Known:
        """Сообщения сотрудника с постоянными id. В new — только то, чего модель ещё не видела (решение 3.2)."""
        known = Known()
        keys, seen = ctx.d.setdefault("mkeys", {}), set(ctx.d.get("seen") or [])
        for m in await store.messages(ctx.s["id"], PURPOSES):
            uid = str(m["id"])
            key = keys.setdefault(uid, f"m{len(keys) + 1}")
            known.ids[key], known.texts[key], known.times[key] = uid, m["text"], m["created_at"]
            if uid not in seen:
                old = keys.get(str(m["previous_id"]))
                known.new.append({"id": key, "text": m["text"], **({"replaces": old} if old else {})})
                seen.add(uid)
        for uid, previous in await store.deleted_messages(ctx.s["id"]):
            if uid not in seen and previous in keys:
                known.new.append({"id": keys[previous], "text": "", "deleted": True})
                seen.add(uid)
        ctx.d["seen"] = sorted(seen)
        return known

    # ------------------------------------------------------------------ первичный разбор

    def _next_tid(self, ctx: S) -> str:
        """Временный ID темы не повторяется в пределах обращения, даже если тему убрали."""
        ctx.d["tid_seq"] = ctx.d.get("tid_seq", 0) + 1
        return f"t{ctx.d['tid_seq']}"

    async def _codes(self, ctx: S) -> tuple[dict, set]:
        snap = await self._snapshot(ctx)
        return {code: t["kind"] for code, t in snap["types"].items()}, set(snap.get("regulations") or {})

    async def _analysis(self, ctx: S, emergency: bool):
        ctx.d["appeal"] = str(await store.ensure_appeal(ctx.s, str(settings.get("routing_mode"))))
        codes, regs = await self._codes(ctx)
        known = await self._messages(ctx)
        result = await self._ai(ctx, "analysis", prompts.analysis(known.new, emergency, self._removed_titles(ctx)),
                                lambda c, final: validate.analysis(c, codes, regs, known.texts, final))
        old = [t for t in ctx.d.get("topics") or [] if t.get("removed") or t.get("registered")]
        if result is None:
            topic = await self._topic_from_text(ctx, " ".join(m["text"] for m in await store.messages(ctx.s["id"], ("description",))))
            topic.update(title="Ваше обращение", fallback=True)
            ctx.d["topics"] = old + [topic]
            if emergency:  # сбой ИИ после красной кнопки — считаем угрозу установленной (решение 3.4)
                ctx.d.update(danger_tids=[topic["tid"]], resume="list")
                await self._emergency_phone(ctx)
                return
            await ctx.say(T("AI_UNAVAILABLE"))
            await self._create_problems(ctx)
            await self._start_questions(ctx)
            return
        ctx.s["language"] = result["language"]
        topics = self._unique(result["topics"])
        for t in topics:
            t["tid"] = self._next_tid(ctx)
            self._bind_quotes(t, known)
            q = f" · «{t['quotes'][0]['text'][:80]}»" if t["quotes"] else ""
            ctx.note(f"{t['tid']}: {t['kind']}, {t['code'] or 'без кода'}, угроза {t['danger']} — {t['title']}{q}")
        ctx.d["topics"] = old + topics
        ctx.note(f"Общая оценка угрозы: {result['danger']}. Язык: {result['language']}")
        await self._judge(ctx, result["danger"], emergency)


class _Event:
    """Одно событие сотрудника: отметка «в работе», сохранение в конце, возврат кнопок при сбое."""

    def __init__(self, engine: Interview, ctx: S, touch: bool):
        self.e, self.ctx, self.touch, self.user = engine, ctx, touch, ctx.user["mm_user_id"]

    async def __aenter__(self):
        self.e._active[self.user] = self.e._active.get(self.user, 0) + 1
        await store.mark_busy(self.ctx.s["id"])

    async def __aexit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                try:
                    await self.e._finish(self.ctx, self.touch)
                except Exception:
                    await self._undo()
                    raise
            elif issubclass(exc_type, Exception):  # отмена при остановке бота: кнопки вернёт recover
                await self._undo()
        finally:
            self.e._active[self.user] -= 1
            if not self.e._active[self.user]:
                del self.e._active[self.user]

    async def _undo(self):
        if self.ctx.msg_id:
            await store.settle(self.ctx.msg_id, "failed")
        await self.e._restore(self.ctx.s["id"])


def build(chat, gateway) -> Interview:
    return Interview(chat, gateway)
