"""
Регистрация обращения (V3/03 §2, 13 §4.4) и пакеты доставки.

Регистрация выполняется одной транзакцией: номер обращения, постоянные номера проблем
(экстренная закреплена первой, затем активные, затем отозванные), статусы, пакеты для хаба и
ведомств по режиму и задания outbox. На этапе 1 задания не отправляются — их возьмёт этап 3.
"""

from .. import db, settings, texts
from ..ai.validate import official
from . import store
from .util import appeal_number

LEVEL = {"P0": "Критический", "P1": "Высокий", "P2": "Средний", "P3": "Низкий"}


def label(seq: int, order: int, total: int | None, dept: str) -> str:
    base = f"{appeal_number(seq)}-{order}"
    return f"{base}/{total}-{dept}" if total else f"{base}-{dept}"


async def _transcript(conn, session_id) -> list[str]:
    rows = await conn.fetch("SELECT direction, text, text_source, event FROM messages WHERE session_id = $1 "
                            "ORDER BY created_at, observed_at, id", session_id)
    out = []
    for r in rows:
        who = "Сотрудник" if r["direction"] == "in" else "Бот"
        mark = {"edited": " (сообщение изменено)", "deleted": " (сообщение удалено)",
                "gap": " (пробел архива: прежний текст не получен)"}.get(r["event"], "")
        if r["text_source"] == "voice_transcription":
            mark = f" ({texts.t('VOICE_MARK')})"
        if r["text"] or mark:
            out.append(f"{who}{mark}: {r['text']}")
    return out


async def _rows(conn, appeal_id, seq: int) -> list[dict]:
    rows = await conn.fetch(
        "SELECT p.*, c.code, c.name AS type_name, d.key AS dept_key, d.name AS dept_name, d.connected_at "
        "FROM problems p LEFT JOIN categories c ON c.id = p.category_id LEFT JOIN departments d ON d.id = p.department_id "
        "WHERE p.appeal_id = $1 AND p.final_order IS NOT NULL ORDER BY p.final_order", appeal_id)
    total = sum(1 for r in rows if r["status"] != "cancelled") or None
    out = []
    for r in rows:
        quotes = await conn.fetch("SELECT text, translation FROM problem_quotes WHERE problem_id = $1 ORDER BY start_offset", r["id"])
        files = [f["name"] for f in await conn.fetch(store.PROBLEM_FILES, r["id"])]
        answers = [f"{a['prompt_snapshot']}{' (' + a['about'] + ')' if a['about'] else ''} — "
                   f"{a['value'] or {'unknown': texts.t('VALUE_UNKNOWN'), 'refused': texts.t('VALUE_REFUSED')}.get(a['state'], '')}"
                   for a in await conn.fetch(
                       "SELECT q.*, COALESCE(x.label, e.label, '') AS about FROM question_instances q "
                       "LEFT JOIN persons x ON x.id = q.person_id LEFT JOIN episodes e ON e.id = q.episode_id "
                       "WHERE q.problem_id = $1 AND q.state IN ('answered', 'unknown', 'refused') "
                       "ORDER BY (q.origin = 'ai'), q.position, q.scope_key", r["id"])]
        dept = r["dept_key"] or "НЕОПР"
        is_cancelled = r["status"] == "cancelled"
        out.append({
            "problem_id": str(r["id"]), "order": r["final_order"],
            "number": label(seq, r["final_order"], None if (is_cancelled or r["emergency_registered_at"]) else total,
                            r["dept_name"] or dept),
            "kind": r["kind"], "title": r["title"],
            "summary": r["summary_official"] or official(r["kind"], r["summary_text"] or r["restatement"]),
            "code": r["code"], "type_name": r["type_name"], "quotes": [q["text"] for q in quotes],
            "quote_translations": [q["translation"] for q in quotes if q["translation"]],
            "department": r["dept_key"], "department_connected": r["connected_at"] is not None,
            "priority": "Отменено" if is_cancelled else LEVEL.get(r["current_priority"], "Средний"),
            "files": files, "answers": answers, "manual_review": r["needs_manual_review"], "manual_reason": r["manual_reason"],
        })
    return out


async def build_packages(conn, appeal: dict, session_id, kind: str, only: list[str]) -> list[dict]:
    """Пакеты по режиму обращения: хаб получает всё, в режиме «Хаб + ведомства» — и каждое
    подключённое ведомство свою часть. Неподключённое ведомство и проблема без кода — у хаба."""
    rows = [r for r in await _rows(conn, appeal["id"], appeal["public_sequence"]) if r["problem_id"] in only]
    transcript = await _transcript(conn, session_id)
    profile = await conn.fetchrow("SELECT full_name, job_title, workplace, unit_format, phone, inaccuracy_comment "
                                  "FROM applicant_profiles WHERE appeal_id = $1", appeal["id"])
    applicant = {k: v for k, v in dict(profile).items() if v} if profile else {}
    packages = [{"recipient": "hub", "rows": rows, "transcript": transcript}]
    if appeal["routing_mode_snapshot"] == "hub_and_departments":
        by_dept = {}
        for r in rows:
            if r["department"] and r["department_connected"]:
                by_dept.setdefault(r["department"], []).append(r)
        for dept, items in by_dept.items():
            packages.append({"recipient": dept, "rows": items, "transcript": None})
    out = []
    for p in packages:
        content = {"appeal": appeal_number(appeal["public_sequence"]), "kind": kind, "applicant": applicant, **p}
        pkg_id = await conn.fetchval("INSERT INTO delivery_packages(appeal_id, recipient_key, kind, content) "
                                     "VALUES ($1, $2, $3, $4) RETURNING id", appeal["id"], p["recipient"], kind, content)
        await conn.execute("INSERT INTO outbox(package_id, idempotency_key) VALUES ($1, $2)",
                           pkg_id, f"{appeal['id']}:{kind}:{p['recipient']}:{','.join(r['problem_id'] for r in p['rows'])}")
        out.append(content)
    return out


async def register(session: dict, appeal_id, profile: dict | None, emergency_pids: list | None = None) -> tuple[dict, list[dict]]:
    """Регистрирует обращение или его экстренные проблемы. Возвращает (обращение, пакеты).
    Повтор после сбоя безопасен: номер прежний, пакеты строятся только для впервые закреплённых проблем."""
    async with db.pool().acquire() as conn, conn.transaction():
        appeal = dict(await conn.fetchrow("SELECT * FROM appeals WHERE id = $1 FOR UPDATE", appeal_id))
        if appeal["public_sequence"] is None:
            seq = await conn.fetchval("SELECT nextval('appeal_number_seq')")
            appeal = dict(await conn.fetchrow("UPDATE appeals SET public_sequence = $2, registered_at = now() "
                                              "WHERE id = $1 RETURNING *", appeal_id, seq))
        used = await conn.fetchval("SELECT COALESCE(MAX(final_order), 0) FROM problems WHERE appeal_id = $1", appeal_id)
        fixed = []
        if emergency_pids:
            kind = "EMERGENCY"
            for pid in emergency_pids:
                if await conn.fetchval("UPDATE problems SET final_order = $2, status = 'open', current_priority = 'P0', "
                                       "current_danger = TRUE, emergency_registered_at = now() WHERE id = $1 "
                                       "AND final_order IS NULL RETURNING id", pid, used + len(fixed) + 1):
                    fixed.append(str(pid))
        else:
            kind = "INITIAL"
            pending = await conn.fetch("SELECT id FROM problems WHERE appeal_id = $1 AND final_order IS NULL "
                                       "AND status IN ('draft', 'confirmed', 'cancelled') ORDER BY (status = 'cancelled'), position",
                                       appeal_id)
            for n, r in enumerate(pending, used + 1):
                await conn.execute("UPDATE problems SET final_order = $2, status = CASE WHEN status = 'cancelled' "
                                   "THEN 'cancelled' ELSE 'open' END WHERE id = $1", r["id"], n)
            fixed = [str(r["id"]) for r in pending]
        if fixed and profile is not None:
            await conn.execute(
                "INSERT INTO applicant_profiles(appeal_id, full_name, job_title, workplace, unit_format, phone, "
                "field_sources, inaccuracy_comment, confirmed_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8, "
                "CASE WHEN $9 THEN now() END) "
                "ON CONFLICT (appeal_id) DO UPDATE SET full_name = EXCLUDED.full_name, job_title = EXCLUDED.job_title, "
                "workplace = EXCLUDED.workplace, unit_format = EXCLUDED.unit_format, "
                "phone = COALESCE(NULLIF(EXCLUDED.phone, ''), applicant_profiles.phone), "
                "field_sources = EXCLUDED.field_sources, inaccuracy_comment = EXCLUDED.inaccuracy_comment, "
                "confirmed_at = EXCLUDED.confirmed_at",
                appeal_id, profile.get("full_name", ""), profile.get("job_title", ""), profile.get("workplace", ""),
                profile.get("unit_format", ""), profile.get("phone", ""), profile.get("sources", {}),
                profile.get("comment", ""), not emergency_pids)
        await conn.execute("UPDATE files SET appeal_id = $1 WHERE session_id = $2", appeal_id, session["id"])
        await conn.execute("UPDATE messages SET appeal_id = $1 WHERE session_id = $2", appeal_id, session["id"])
        packages = await build_packages(conn, appeal, session["id"], kind, fixed) if fixed else []
        return appeal, packages


async def queue_event(appeal_id, kind: str, problem_ids: list, payload: dict, hub: dict | None = None) -> dict:
    """Пост в ветку обращения для этапа 3: дополнение, запрос статуса, отзыв. hub — своё содержание для
    хаба, когда проблему ведёт ведомство (в режиме «Хаб + ведомства» хаб только уведомляется)."""
    async with db.pool().acquire() as conn, conn.transaction():
        appeal = dict(await conn.fetchrow("SELECT * FROM appeals WHERE id = $1", appeal_id))
        departments = []
        if appeal["routing_mode_snapshot"] == "hub_and_departments":
            departments = [dict(r) for r in await conn.fetch(
                "SELECT DISTINCT d.key, d.name FROM problems p JOIN departments d ON d.id = p.department_id "
                "WHERE p.id = ANY($1) AND d.connected_at IS NOT NULL ORDER BY d.key", [str(p) for p in problem_ids])]
        base = {"appeal": appeal_number(appeal["public_sequence"]), "problems": [str(p) for p in problem_ids]}
        for rcpt in ["hub"] + [d["key"] for d in departments]:
            content = {**base, "kind": kind, **payload}
            if rcpt == "hub" and hub and departments:
                content.update({k: v.replace("{departments}", ", ".join(d["name"] for d in departments)) for k, v in hub.items()})
            pkg = await conn.fetchval("INSERT INTO delivery_packages(appeal_id, recipient_key, kind, content) "
                                      "VALUES ($1, $2, $3, $4) RETURNING id", appeal_id, rcpt, content["kind"], content)
            await conn.execute("INSERT INTO outbox(package_id, idempotency_key) VALUES ($1, $2)", pkg, f"{pkg}")
        return {"recipients": ["hub"] + [d["key"] for d in departments], **base, "kind": kind}


async def problem_number(pid) -> str:
    """Обозначение проблемы для получателя, как в пакете регистрации."""
    async with db.pool().acquire() as conn:
        row = await conn.fetchrow("SELECT a.id, a.public_sequence FROM problems p JOIN appeals a ON a.id = p.appeal_id WHERE p.id = $1", pid)
        return next(r["number"] for r in await _rows(conn, row["id"], row["public_sequence"]) if r["problem_id"] == str(pid))


def preview(packages: list[dict]) -> list[str]:
    """Черновая запись тестового режима: кому уйдёт пакет и что в нём."""
    lines = []
    mode = settings.get("routing_mode")
    for p in packages:
        who = "Единый хаб" if p["recipient"] == "hub" else f"Ведомство {p['recipient']}"
        lines.append(f"Пакет {p['kind']} → {who} (режим {mode}), задание в очереди отправки")
        for r in p["rows"]:
            quote = f" · «{r['quotes'][0]}»" if r["quotes"] else ""
            code = f"{r['code']} {r['type_name']}" if r["code"] else "без кода"
            lines.append(f"• {r['number']} · {code} · {r['priority']}{quote}")
            lines.append(f"  Суть: {r['summary']}")
            if r["files"]:
                lines.append("  Файлы: " + ", ".join(r["files"]))
        if p.get("transcript"):
            lines.append(f"  Переписка: {len(p['transcript'])} сообщений")
    return lines
