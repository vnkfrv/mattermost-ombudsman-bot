"""
Доступ к БД для сценария опроса: пользователи, сессии, обращения, проблемы, сообщения,
вопросы, файлы и таймеры.
"""

from datetime import datetime, timezone

from .. import db

UTC = timezone.utc


def now() -> datetime:
    return datetime.now(UTC)


async def user(mm_user_id: str, username: str = "", display_name: str = "") -> dict:
    row = await db.pool().fetchrow(
        "INSERT INTO users(mm_user_id, username, display_name) VALUES ($1, $2, $3) "
        "ON CONFLICT (mm_user_id) DO UPDATE SET last_seen_at = now(), "
        "username = CASE WHEN EXCLUDED.username <> '' THEN EXCLUDED.username ELSE users.username END, "
        "display_name = CASE WHEN EXCLUDED.display_name <> '' THEN EXCLUDED.display_name ELSE users.display_name END "
        "RETURNING *", mm_user_id, username, display_name)
    return dict(row)


async def active_session(user_id) -> dict | None:
    row = await db.pool().fetchrow("SELECT * FROM sessions WHERE user_id = $1 AND closed_at IS NULL", user_id)
    return dict(row) if row else None


async def session_by_id(session_id) -> dict | None:
    row = await db.pool().fetchrow("SELECT * FROM sessions WHERE id = $1", session_id)
    return dict(row) if row else None


async def new_session(user_id, channel_id: str, state: str, threshold: int, data: dict) -> dict:
    row = await db.pool().fetchrow(
        "INSERT INTO sessions(user_id, dm_channel_id, state, threshold, data) VALUES ($1, $2, $3, $4, $5) RETURNING *",
        user_id, channel_id, state, threshold, data)
    return dict(row)


async def save_session(s: dict):
    await db.pool().execute(
        "UPDATE sessions SET state = $2, state_version = $3, data = $4, word_count = $5, round_no = $6, "
        "language = $7, catalog_version_id = $8, entry_mode = $9, last_activity_at = $10, warnings_sent = $11, "
        "abandoned_at = $12, closed_at = $13, busy_since = NULL WHERE id = $1",
        s["id"], s["state"], s["state_version"], s["data"], s["word_count"], s["round_no"], s["language"],
        s["catalog_version_id"], s["entry_mode"], s["last_activity_at"], s["warnings_sent"], s["abandoned_at"],
        s["closed_at"])


async def mark_busy(session_id):
    """Событие взято в работу. Снимает отметку save_session; осталась — обработку прервал перезапуск."""
    await db.pool().execute("UPDATE sessions SET busy_since = now() WHERE id = $1", session_id)


async def clear_busy(session_id):
    await db.pool().execute("UPDATE sessions SET busy_since = NULL WHERE id = $1", session_id)


async def open_sessions() -> list[dict]:
    rows = await db.pool().fetch("SELECT s.*, u.mm_user_id FROM sessions s JOIN users u ON u.id = s.user_id "
                                 "WHERE s.closed_at IS NULL ORDER BY s.last_activity_at")
    return [dict(r) for r in rows]


async def add_message(session_id, direction: str, text: str, post_id: str | None = None, file_ids=None,
                      purpose: str = "", appeal_id=None, voice_file_id=None, text_source="typed"):
    return await db.pool().fetchval(
        "INSERT INTO messages(session_id, appeal_id, mm_post_id, direction, text, file_ids, purpose, voice_file_id, text_source) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) ON CONFLICT DO NOTHING RETURNING id",
        session_id, appeal_id, post_id, direction, text, list(file_ids or []), purpose, voice_file_id, text_source)


async def messages(session_id, purposes: tuple) -> list[dict]:
    """Действующие версии сообщений сотрудника по порядку. Заменённые и удалённые остаются в архиве."""
    rows = await db.pool().fetch("SELECT id, text, purpose, previous_id, created_at FROM messages WHERE session_id = $1 "
                                 "AND direction = 'in' AND purpose = ANY($2) AND superseded_at IS NULL "
                                 "AND event IN ('posted', 'edited') ORDER BY created_at, observed_at, id",
                                 session_id, list(purposes))
    return [dict(r) for r in rows]


async def known_post(post_id: str) -> bool:
    return bool(await db.pool().fetchval("SELECT count(*) FROM messages WHERE mm_post_id = $1 AND direction = 'in'", post_id))


async def pending_messages(session_id) -> list[dict]:
    rows = await db.pool().fetch("SELECT * FROM messages WHERE session_id = $1 AND direction = 'in' AND purpose = 'pending' "
                                 "ORDER BY created_at", session_id)
    return [dict(r) for r in rows]


async def set_purpose(message_id, purpose: str):
    await db.pool().execute("UPDATE messages SET purpose = $2 WHERE id = $1", message_id, purpose)


async def settle(message_id, purpose: str = "other"):
    """Сообщение обработано, но ни к чему не отнесено: остаётся только в переписке."""
    await db.pool().execute("UPDATE messages SET purpose = $2 WHERE id = $1 AND purpose = 'pending'", message_id, purpose)


async def deleted_messages(session_id) -> list[tuple[str, str]]:
    rows = await db.pool().fetch("SELECT id, previous_id FROM messages WHERE session_id = $1 AND event = 'deleted' "
                                 "ORDER BY observed_at", session_id)
    return [(str(r["id"]), str(r["previous_id"])) for r in rows]


async def current_message(post_id: str) -> dict | None:
    row = await db.pool().fetchrow("SELECT * FROM messages WHERE mm_post_id = $1 AND direction = 'in' "
                                   "AND superseded_at IS NULL", post_id)
    return dict(row) if row else None


async def add_version(old: dict, text: str, event: str):
    """Правка или удаление поста — новая строка, прежний текст сохраняется (03 §4)."""
    async with db.pool().acquire() as conn, conn.transaction():
        await conn.execute("UPDATE messages SET superseded_at = now() WHERE id = $1", old["id"])
        return await conn.fetchval(
            "INSERT INTO messages(session_id, appeal_id, mm_post_id, direction, text, file_ids, purpose, text_source, "
            "created_at, previous_id, event) VALUES ($1, $2, $3, 'in', $4, $5, $6, 'typed', $7, $8, $9) RETURNING id",
            old["session_id"], old["appeal_id"], old["mm_post_id"], text, old["file_ids"], old["purpose"],
            old["created_at"], old["id"], event)


async def add_gap(channel_id: str, post_id: str, text: str) -> bool:
    """Изменили пост, исходного текста которого бот не видел: в архиве отмечается пробел (13 §4.4)."""
    session_id = await db.pool().fetchval("SELECT id FROM sessions WHERE dm_channel_id = $1 ORDER BY created_at DESC LIMIT 1",
                                          channel_id)
    if not session_id:
        return False
    await db.pool().execute(
        "INSERT INTO messages(session_id, appeal_id, mm_post_id, direction, text, purpose, event) "
        "VALUES ($1, (SELECT id FROM appeals WHERE session_id = $1), $2, 'in', $3, 'gap', 'gap') ON CONFLICT DO NOTHING",
        session_id, post_id, text)
    return True


async def set_post_text(post_id: str, text: str):
    await db.pool().execute("UPDATE messages SET text = $2 WHERE mm_post_id = $1 AND direction = 'out'", post_id, text)


async def post_text(post_id: str) -> str:
    return await db.pool().fetchval("SELECT text FROM messages WHERE mm_post_id = $1 AND direction = 'out'", post_id) or ""


async def ensure_appeal(session: dict, routing_mode: str):
    appeal_id = await db.pool().fetchval("SELECT id FROM appeals WHERE session_id = $1", session["id"])
    if appeal_id:
        return appeal_id
    appeal_id = await db.pool().fetchval(
        "INSERT INTO appeals(session_id, user_id, routing_mode_snapshot) VALUES ($1, $2, $3) RETURNING id",
        session["id"], session["user_id"], routing_mode)
    await db.pool().execute("UPDATE messages SET appeal_id = $1 WHERE session_id = $2", appeal_id, session["id"])
    return appeal_id


async def problems(appeal_id) -> list[dict]:
    rows = await db.pool().fetch("SELECT * FROM problems WHERE appeal_id = $1 ORDER BY position, created_at", appeal_id)
    return [dict(r) for r in rows]


async def problem(pid) -> dict:
    return dict(await db.pool().fetchrow("SELECT * FROM problems WHERE id = $1", pid))


async def add_reason(pid, reason: str):
    """Отметка ручного разбора. Причины накапливаются: новая не стирает прежние."""
    await db.pool().execute(
        "UPDATE problems SET needs_manual_review = TRUE, manual_reason = CASE WHEN manual_reason = '' THEN $2 "
        "WHEN $2 = ANY(string_to_array(manual_reason, '; ')) THEN manual_reason ELSE manual_reason || '; ' || $2 END "
        "WHERE id = $1", pid, reason.replace("; ", ", "))


async def drop_reason(pid, reason: str):
    await db.pool().execute(
        "UPDATE problems SET manual_reason = r.rest, needs_manual_review = r.rest <> '' FROM (SELECT "
        "array_to_string(array_remove(string_to_array(manual_reason, '; '), $2), '; ') AS rest FROM problems WHERE id = $1) r "
        "WHERE id = $1", pid, reason)


async def instances(problem_id, origin: str | None = None) -> list[dict]:
    rows = await db.pool().fetch(
        "SELECT q.*, COALESCE(a.label, e.label, '') AS about FROM question_instances q "
        "LEFT JOIN persons a ON a.id = q.person_id LEFT JOIN episodes e ON e.id = q.episode_id "
        "WHERE q.problem_id = $1 AND ($2::text IS NULL OR q.origin = $2) "
        "ORDER BY (q.origin = 'ai'), q.position, q.scope_key", problem_id, origin)
    return [dict(r) for r in rows]


async def instance(instance_id) -> dict:
    return dict(await db.pool().fetchrow(
        "SELECT q.*, COALESCE(a.label, e.label, '') AS about FROM question_instances q "
        "LEFT JOIN persons a ON a.id = q.person_id LEFT JOIN episodes e ON e.id = q.episode_id WHERE q.id = $1", instance_id))


async def set_answer(instance_id, state: str, value: str, source: str, message_id=None, quote: str = "", normalized=None):
    async with db.pool().acquire() as conn, conn.transaction():
        await conn.execute("UPDATE question_instances SET state = $2, value = $3, source = $4, source_message_id = $5, "
                           "source_quote = $6, normalized = $7, answered_at = now() WHERE id = $1",
                           instance_id, state, value, source, message_id, quote, normalized)
        await conn.execute("INSERT INTO answer_versions(instance_id, state, value, source, message_id) "
                           "VALUES ($1, $2, $3, $4, $5)", instance_id, state, value, source, message_id)


async def files(session_id) -> list[dict]:
    """Файлы оформления, которые сейчас куда-то относятся или ждут выбора проблемы."""
    rows = await db.pool().fetch(
        "SELECT f.* FROM files f WHERE f.session_id = $1 AND f.removed_at IS NULL AND (f.scope IN ('pending', 'common') "
        "OR EXISTS (SELECT 1 FROM file_scopes s WHERE s.file_id = f.id AND s.removed_at IS NULL)) ORDER BY f.created_at",
        session_id)
    return [dict(r) for r in rows]


PROBLEM_FILES = ("SELECT f.* FROM files f JOIN problems p ON p.id = $1 LEFT JOIN file_scopes s ON s.file_id = f.id "
                 "AND s.problem_id = p.id AND s.removed_at IS NULL WHERE f.removed_at IS NULL "
                 "AND (s.problem_id IS NOT NULL OR (f.scope = 'common' AND f.session_id = "
                 "(SELECT session_id FROM appeals WHERE id = p.appeal_id))) ORDER BY f.created_at")


async def problem_files(problem_id) -> list[dict]:
    return [dict(r) for r in await db.pool().fetch(PROBLEM_FILES, problem_id)]


async def add_file(session_id, mm_file_id: str, name: str, mime: str, size: int, message_id, problem_id=None, appeal_id=None):
    fid = await db.pool().fetchval(
        "INSERT INTO files(session_id, appeal_id, mm_file_id, name, mime, size, message_id) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (session_id, mm_file_id) DO UPDATE SET removed_at = NULL "
        "RETURNING id", session_id, appeal_id, mm_file_id, name, mime, size, message_id)
    if problem_id:
        await attach_file(fid, problem_id)
    return fid


async def attach_file(file_id, problem_id):
    await db.pool().execute("UPDATE files SET scope = 'problem' WHERE id = $1", file_id)
    await db.pool().execute("INSERT INTO file_scopes(file_id, problem_id) VALUES ($1, $2) "
                            "ON CONFLICT (file_id, problem_id) DO UPDATE SET removed_at = NULL, added_at = now()",
                            file_id, problem_id)


async def detach_file(file_id, problem_id, others: list):
    """Файл убран из одной проблемы. Общий файл остаётся у остальных; связь хранится с датой снятия."""
    async with db.pool().acquire() as conn, conn.transaction():
        if await conn.fetchval("SELECT scope FROM files WHERE id = $1", file_id) == "common":
            await conn.execute("UPDATE files SET scope = 'problem' WHERE id = $1", file_id)
            for pid in others:
                await conn.execute("INSERT INTO file_scopes(file_id, problem_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", file_id, pid)
        await conn.execute("INSERT INTO file_scopes(file_id, problem_id, removed_at) VALUES ($1, $2, now()) "
                           "ON CONFLICT (file_id, problem_id) DO UPDATE SET removed_at = now()", file_id, problem_id)


async def schedule(kind: str, due_at: datetime, session_id=None, appeal_id=None, key: str = ""):
    await db.pool().execute(
        "INSERT INTO timers(kind, session_id, appeal_id, due_at, dedup_key) VALUES ($1, $2, $3, $4, $5) "
        "ON CONFLICT (dedup_key) DO UPDATE SET due_at = EXCLUDED.due_at, state = 'pending'",
        kind, session_id, appeal_id, due_at, key or f"{kind}:{session_id or appeal_id}")


async def cancel_timers(session_id, kinds: tuple):
    await db.pool().execute("UPDATE timers SET state = 'cancelled' WHERE session_id = $1 AND kind = ANY($2) "
                            "AND state = 'pending'", session_id, list(kinds))


async def due_timers(limit: int = 50) -> list[dict]:
    """Наступившие таймеры. Отметку «выполнен» ставит обработчик после работы: перезапуск не теряет срок."""
    rows = await db.pool().fetch("SELECT * FROM timers WHERE state = 'pending' AND due_at <= now() ORDER BY due_at LIMIT $1", limit)
    return [dict(r) for r in rows]


async def timer_is_due(timer_id) -> bool:
    return bool(await db.pool().fetchval("SELECT state = 'pending' AND due_at <= now() FROM timers WHERE id = $1", timer_id))


async def timer_done(timer_id, due_at):
    """due_at — срок, который обработан: перенесённый за это время таймер остаётся в силе."""
    await db.pool().execute("UPDATE timers SET state = 'done' WHERE id = $1 AND state = 'pending' AND due_at = $2", timer_id, due_at)


async def timer_retry(timer_id, seconds: int = 60):
    await db.pool().execute("UPDATE timers SET due_at = now() + make_interval(secs => $2) WHERE id = $1 AND state = 'pending'",
                            timer_id, seconds)


async def previous_phone(user_id) -> str:
    return await db.pool().fetchval(
        "SELECT p.phone FROM applicant_profiles p JOIN appeals a ON a.id = p.appeal_id "
        "WHERE a.user_id = $1 AND p.phone <> '' ORDER BY a.registered_at DESC NULLS LAST LIMIT 1", user_id) or ""


async def recent_appeals(user_id, days: int = 7) -> list[dict]:
    rows = await db.pool().fetch(
        "SELECT a.* FROM appeals a WHERE a.user_id = $1 AND a.registered_at IS NOT NULL AND ("
        "a.registered_at > now() - make_interval(days => $2) OR EXISTS (SELECT 1 FROM problems p WHERE p.appeal_id = a.id "
        "AND p.status NOT IN ('closed', 'cancelled', 'withdrawn', 'removed', 'abandoned', 'redirected') "
        "AND p.final_order IS NOT NULL)) ORDER BY a.registered_at DESC LIMIT 10", user_id, days)
    return [dict(r) for r in rows]


async def appeals_today(user_id, tz: str) -> int:
    """Обращения за календарные сутки: LIMIT_APPEALS обещает новую попытку «завтра»."""
    return await db.pool().fetchval(
        "SELECT count(*) FROM appeals WHERE user_id = $1 AND registered_at >= date_trunc('day', now() AT TIME ZONE $2) "
        "AT TIME ZONE $2", user_id, tz) or 0


async def messages_last_hour(user_id) -> int:
    return await db.pool().fetchval(
        "SELECT count(*) FROM messages m JOIN sessions s ON s.id = m.session_id WHERE s.user_id = $1 AND m.direction = 'in' "
        "AND m.previous_id IS NULL AND m.purpose <> 'choice' AND m.created_at > now() - interval '1 hour'", user_id) or 0
