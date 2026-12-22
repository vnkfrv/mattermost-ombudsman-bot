"""
Каталог: разбор книги по шаблону 14, проверки импорта (V3/13 §4.3) и снимок версии.

Импорт с ошибками ничего не меняет. Отсутствие строки не означает удаления: удаление —
отдельное явное действие (этап 2). На этапе 1 книга загружается утилитой
tools/load_catalog.py, на этапе 2 тот же разбор вызывает меню «Классификатор».
"""

import hashlib
from dataclasses import dataclass, field

from . import xlsx

HEADERS = {
    "Группы": ["ID группы", "Название группы"],
    "Типы": ["ID типа", "Код", "ID группы", "Название типа", "Вид обращения", "Код ведомства", "Приоритет",
             "Рассмотреть на экстренность", "Требуется подтверждение решения", "Ключевые слова", "Признаки", "Исключения"],
    "Вопросы": ["ID вопроса", "Текст вопроса", "Формат ответа", "Варианты ответа", "Смысловая роль", "Разрешить «Не знаю»"],
    "Связи": ["ID типа", "ID вопроса", "Порядок", "Условие показа"],
    "Ведомства": ["Код ведомства", "Название для сверки"],
    "Регламенты": ["ID регламента", "Тема", "Ключевые слова", "Текст ответа", "Ссылка", "Код ведомства", "Дата утверждения"],
}
KINDS = {"Жалоба": "complaint", "Благодарность": "thanks", "Предложение": "suggestion", "Вопрос": "question"}
PRIORITIES = {"Критический": "P0", "Высокий": "P1", "Средний": "P2", "Низкий": "P3"}
FORMATS = ["Текст", "Дата", "Период", "Число", "Сумма", "Телефон", "Да или нет", "Выбор из списка", "Файл или текст"]
ROLES = ["Прочее", "Участник", "Дата события", "Место события", "Свидетели", "Материалы"]
CONDITIONS = {"": "always", "Всегда": "always", "Указан другой человек": "person_involved",
              "Речь о выплате": "payment_relevant", "Речь о трудоустройстве или увольнении": "employment_relevant",
              "Сотрудник уже обращался": "previous_escalation"}
CONDITION_TEXT = {
    "always": "всегда",
    "person_involved": "в ситуации участвует конкретный человек",
    "payment_relevant": "сотрудник оспаривает сумму, срок или период выплаты",
    "employment_relevant": "ситуация касается приёма, перевода, увольнения или отпуска",
    "previous_escalation": "сотрудник сообщил о предыдущем обращении по этой ситуации",
}
YES_NO = {"Да": True, "Нет": False}


class CatalogError(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


@dataclass
class Catalog:
    groups: dict = field(default_factory=dict)        # G01 -> name
    departments: dict = field(default_factory=dict)   # HR -> name
    types: dict = field(default_factory=dict)         # T001 -> dict
    questions: dict = field(default_factory=dict)     # Q001 -> dict
    links: dict = field(default_factory=dict)         # T001 -> [(pos, Q, condition)]
    regulations: dict = field(default_factory=dict)   # R001 -> dict
    source_hash: str = ""

    def snapshot(self) -> dict:
        """Снимок для сессии: всё, что нужно опросу, по коду типа."""
        types = {}
        for tid, t in self.types.items():
            qs = []
            for pos, qid, cond in sorted(self.links.get(tid, [])):
                q = self.questions[qid]
                qs.append({"qid": qid, "position": pos, "condition": cond, **q})
            types[t["code"]] = {**t, "tid": tid, "group_name": self.groups.get(t["group"], ""), "questions": qs}
        return {"types": types, "regulations": self.regulations, "departments": self.departments,
                "groups": self.groups, "source_hash": self.source_hash}


def _rows(book: dict, sheet: str, errors: list) -> list[tuple[int, dict]]:
    rows = book.get(sheet)
    if rows is None:
        errors.append(f"Нет листа «{sheet}»")
        return []
    head = [h.strip() for h in (rows[0] if rows else [])]
    want = HEADERS[sheet]
    if head[:len(want)] != want:
        i = next(i for i, name in enumerate(want) if i >= len(head) or head[i] != name)
        got = f"«{head[i]}»" if i < len(head) and head[i] else "пусто"
        errors.append(f"Лист «{sheet}», строка 1: заголовки изменены — вместо поля «{want[i]}» {got}")
        return []
    out = []
    for n, row in enumerate(rows[1:], 2):
        values = [(row[i] if i < len(row) else "").strip() for i in range(len(want))]
        if any(values):
            out.append((n, dict(zip(want, values))))
    return out


def parse(data: bytes) -> Catalog:
    errors: list[str] = []
    try:
        book = xlsx.read(data)
    except Exception as e:  # noqa: BLE001 — повреждённый файл
        raise CatalogError([f"Файл не читается как xlsx: {e}"]) from None
    cat = Catalog(source_hash=hashlib.sha256(data).hexdigest())

    def bad(sheet, n, name, what):
        """Отказ всегда называет лист, строку и поле (A3-02)."""
        errors.append(f"Лист «{sheet}», строка {n}, поле «{name}»: {what}")

    def need(sheet, n, row, name):
        if not row[name]:
            bad(sheet, n, name, "не заполнено")
        return bool(row[name])

    for n, row in _rows(book, "Ведомства", errors):
        if need("Ведомства", n, row, "Код ведомства"):
            cat.departments[row["Код ведомства"]] = row["Название для сверки"] or row["Код ведомства"]
    for n, row in _rows(book, "Группы", errors):
        if need("Группы", n, row, "ID группы") and need("Группы", n, row, "Название группы"):
            if row["ID группы"] in cat.groups:
                bad("Группы", n, "ID группы", f"повтор ID {row['ID группы']}")
            cat.groups[row["ID группы"]] = row["Название группы"]
    codes = {}
    for n, row in _rows(book, "Типы", errors):
        ok = all([need("Типы", n, row, k) for k in ("ID типа", "Код", "ID группы", "Название типа", "Вид обращения", "Приоритет")])
        if not ok:
            continue
        tid, code = row["ID типа"], row["Код"]
        if tid in cat.types:
            bad("Типы", n, "ID типа", f"повтор ID {tid}")
        if code in codes:
            bad("Типы", n, "Код", f"повтор кода {code}")
        codes[code] = tid
        if row["ID группы"] not in cat.groups:
            bad("Типы", n, "ID группы", f"нет группы {row['ID группы']}")
        if row["Вид обращения"] not in KINDS:
            bad("Типы", n, "Вид обращения", f"неизвестный вид «{row['Вид обращения']}»")
        if row["Приоритет"] not in PRIORITIES:
            bad("Типы", n, "Приоритет", f"неизвестный приоритет «{row['Приоритет']}»")
        dept = row["Код ведомства"]
        if dept and dept not in cat.departments:
            # Неподключённое ведомство: код допустим, создаётся без каналов (решение по ведомствам в 07).
            cat.departments[dept] = dept
        flags = {}
        for name, key, default in (("Рассмотреть на экстренность", "check_emergency", False),
                                   ("Требуется подтверждение решения", "requires_confirmation", True)):
            value = row[name]
            if value and value not in YES_NO:
                bad("Типы", n, name, "допустимо «Да» или «Нет»")
            flags[key] = YES_NO.get(value, default)
        cat.types[tid] = {
            "code": code, "group": row["ID группы"], "name": row["Название типа"],
            "kind": KINDS.get(row["Вид обращения"], "complaint"), "department": dept,
            "priority": PRIORITIES.get(row["Приоритет"], "P2"), **flags,
            "keywords": [k.strip() for k in row["Ключевые слова"].split(",") if k.strip()],
            "indicators": row["Признаки"], "exclusions": row["Исключения"],
        }
    for n, row in _rows(book, "Вопросы", errors):
        if not all([need("Вопросы", n, row, k) for k in ("ID вопроса", "Текст вопроса", "Формат ответа", "Смысловая роль")]):
            continue
        qid = row["ID вопроса"]
        if qid in cat.questions:
            bad("Вопросы", n, "ID вопроса", f"повтор ID {qid}")
        if row["Формат ответа"] not in FORMATS:
            bad("Вопросы", n, "Формат ответа", f"неизвестный формат «{row['Формат ответа']}»")
        if row["Смысловая роль"] not in ROLES:
            bad("Вопросы", n, "Смысловая роль", f"неизвестная роль «{row['Смысловая роль']}»")
        options = [o.strip() for o in row["Варианты ответа"].split(";") if o.strip()]
        if row["Формат ответа"] == "Выбор из списка" and not options:
            bad("Вопросы", n, "Варианты ответа", "для «Выбор из списка» нужны варианты ответа")
        unknown = row["Разрешить «Не знаю»"]
        if unknown and unknown not in YES_NO:
            bad("Вопросы", n, "Разрешить «Не знаю»", "допустимо «Да» или «Нет»")
        cat.questions[qid] = {"text": row["Текст вопроса"], "format": row["Формат ответа"], "options": options,
                              "role": row["Смысловая роль"], "allow_unknown": YES_NO.get(unknown, True)}
    seen, places, link_rows = set(), {}, _rows(book, "Связи", errors)
    for n, row in link_rows:
        if not all([need("Связи", n, row, k) for k in ("ID типа", "ID вопроса", "Порядок")]):
            continue
        tid, qid = row["ID типа"], row["ID вопроса"]
        if tid not in cat.types:
            bad("Связи", n, "ID типа", f"нет типа {tid}")
        if qid not in cat.questions:
            bad("Связи", n, "ID вопроса", f"нет вопроса {qid}")
        if not row["Порядок"].isdigit() or int(row["Порядок"]) < 1:
            bad("Связи", n, "Порядок", "порядок — целое положительное число")
            continue
        if row["Условие показа"] not in CONDITIONS:
            bad("Связи", n, "Условие показа", f"неизвестное условие «{row['Условие показа']}»")
        if (tid, qid) in seen:
            bad("Связи", n, "ID вопроса", f"вопрос {qid} повторяется у типа {tid}")
        seen.add((tid, qid))
        first = places.setdefault((tid, int(row["Порядок"])), n)
        if first != n:
            bad("Связи", n, "Порядок", f"у типа {tid} порядок {row['Порядок']} уже занят в строке {first}")
        cat.links.setdefault(tid, []).append((int(row["Порядок"]), qid, CONDITIONS.get(row["Условие показа"], "always")))
    for tid, links in cat.links.items():
        positions = {p for p, _, _ in links}
        if positions != set(range(1, len(positions) + 1)):
            errors.append(f"Лист «Связи», поле «Порядок»: у типа {tid} порядок должен идти с 1 без пропусков")
    for tid, t in cat.types.items():
        if link_rows and t["kind"] == "complaint" and not cat.links.get(tid):
            errors.append(f"Лист «Связи», поле «ID типа»: у типа жалобы {tid} ({t['code']}) нет ни одного основного вопроса")
    for n, row in _rows(book, "Регламенты", errors):
        if not all([need("Регламенты", n, row, k) for k in ("ID регламента", "Тема", "Текст ответа")]):
            continue
        if row["ID регламента"] in cat.regulations:
            bad("Регламенты", n, "ID регламента", f"повтор ID {row['ID регламента']}")
        dept = row["Код ведомства"]
        if dept and dept not in cat.departments:
            cat.departments[dept] = dept
        cat.regulations[row["ID регламента"]] = {"topic": row["Тема"], "keywords": row["Ключевые слова"],
                                                 "text": row["Текст ответа"], "link": row["Ссылка"],
                                                 "department": dept, "approved": row["Дата утверждения"]}
    if errors:
        raise CatalogError(errors)
    return cat


async def apply(conn, cat: Catalog, source_name: str = "") -> str:
    """Записывает каталог одной транзакцией и создаёт версию со снимком. Возвращает id версии."""
    async with conn.transaction():
        dept_ids = {}
        for key, name in cat.departments.items():
            dept_ids[key] = await conn.fetchval(
                "INSERT INTO departments(key, name) VALUES ($1, $2) "
                "ON CONFLICT (key) DO UPDATE SET name = CASE WHEN departments.name = departments.key "
                "THEN EXCLUDED.name ELSE departments.name END RETURNING id", key, name)
        group_ids = {}
        for gid, name in cat.groups.items():
            group_ids[gid] = await conn.fetchval(
                "INSERT INTO category_groups(external_id, name) VALUES ($1, $2) "
                "ON CONFLICT (external_id) DO UPDATE SET name = EXCLUDED.name, archived_at = NULL RETURNING id", gid, name)
        q_ids = {}
        for qid, q in cat.questions.items():
            q_ids[qid] = await conn.fetchval(
                "INSERT INTO questions(external_id, text, answer_format, answer_options, semantic_role, allow_unknown) "
                "VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (external_id) DO UPDATE SET text = EXCLUDED.text, "
                "answer_format = EXCLUDED.answer_format, answer_options = EXCLUDED.answer_options, "
                "semantic_role = EXCLUDED.semantic_role, allow_unknown = EXCLUDED.allow_unknown, archived_at = NULL "
                "RETURNING id", qid, q["text"], q["format"], q["options"], q["role"], q["allow_unknown"])
        for tid, t in cat.types.items():
            cid = await conn.fetchval(
                "INSERT INTO categories(external_id, code, group_id, name, kind, priority, check_emergency, "
                "department_id, requires_confirmation, indicators, exclusions) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) ON CONFLICT (external_id) DO UPDATE SET "
                "code = EXCLUDED.code, group_id = EXCLUDED.group_id, name = EXCLUDED.name, kind = EXCLUDED.kind, "
                "priority = EXCLUDED.priority, check_emergency = EXCLUDED.check_emergency, "
                "department_id = EXCLUDED.department_id, requires_confirmation = EXCLUDED.requires_confirmation, "
                "indicators = EXCLUDED.indicators, exclusions = EXCLUDED.exclusions, archived_at = NULL RETURNING id",
                tid, t["code"], group_ids[t["group"]], t["name"], t["kind"], t["priority"], t["check_emergency"],
                dept_ids.get(t["department"]) if t["department"] else None, t["requires_confirmation"],
                t["indicators"], t["exclusions"])
            await conn.execute("DELETE FROM category_question_links WHERE category_id = $1", cid)
            for pos, qid, cond in cat.links.get(tid, []):
                await conn.execute("INSERT INTO category_question_links(category_id, question_id, position, condition_code) "
                                   "VALUES ($1, $2, $3, $4)", cid, q_ids[qid], pos, cond)
            await conn.execute("DELETE FROM category_keywords WHERE category_id = $1", cid)
            for kw in t["keywords"]:
                await conn.execute("INSERT INTO category_keywords(category_id, keyword, normalized_keyword) "
                                   "VALUES ($1, $2, $3) ON CONFLICT DO NOTHING", cid, kw, kw.lower())
        for rid, r in cat.regulations.items():
            await conn.execute(
                "INSERT INTO regulations(external_id, topic, keywords, answer_text, link, department_id, approved_at) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (external_id) DO UPDATE SET topic = EXCLUDED.topic, "
                "keywords = EXCLUDED.keywords, answer_text = EXCLUDED.answer_text, link = EXCLUDED.link, "
                "department_id = EXCLUDED.department_id, approved_at = EXCLUDED.approved_at, archived_at = NULL",
                rid, r["topic"], r["keywords"], r["text"], r["link"],
                dept_ids.get(r["department"]) if r["department"] else None, r["approved"])
        return await conn.fetchval("INSERT INTO catalog_versions(source_hash, source_name, snapshot) "
                                   "VALUES ($1, $2, $3) RETURNING id", cat.source_hash, source_name, cat.snapshot())


TYPE_FIELDS = {"name": "название", "kind": "вид", "department": "ведомство", "priority": "приоритет",
               "requires_confirmation": "подтверждение решения", "keywords": "ключевые слова", "indicators": "признаки"}
QUESTION_FIELDS = {"text": "текст", "format": "формат", "role": "смысловая роль", "options": "варианты",
                   "allow_unknown": "«Мне неизвестно»", "condition": "условие", "position": "порядок"}


def changes(old: dict | None, new: dict) -> list[str]:
    """Предпросмотр импорта: какие типы и чем затронет новая версия (A22-09). Сравниваются снимки."""
    before, after, out = (old or {}).get("types", {}), new["types"], []
    for code in sorted(set(before) | set(after)):
        if code not in before or code not in after:
            out.append(f"{code}: тип {'добавлен' if code in after else 'убран'}")
            continue
        a, b = before[code], after[code]
        notes = [name for key, name in TYPE_FIELDS.items() if a.get(key) != b.get(key)]
        qa, qb = ({q["qid"]: q for q in t["questions"]} for t in (a, b))
        for qid in [*qa, *(q for q in qb if q not in qa)]:
            if qid not in qa or qid not in qb:
                notes.append(f"вопрос {qid} {'добавлен' if qid in qb else 'убран'}")
                continue
            fields = [name for key, name in QUESTION_FIELDS.items() if qa[qid].get(key) != qb[qid].get(key)]
            if fields:
                notes.append(f"вопрос {qid}: {', '.join(fields)}")
        if notes:
            out.append(f"{code}: " + "; ".join(notes))
    regs_a, regs_b = (old or {}).get("regulations", {}), new["regulations"]
    out += [f"Регламент {rid}: {'изменён' if rid in regs_a and rid in regs_b else 'добавлен' if rid in regs_b else 'убран'}"
            for rid in sorted(set(regs_a) | set(regs_b)) if regs_a.get(rid) != regs_b.get(rid)]
    return out


async def latest_version(conn) -> tuple[str, dict] | None:
    row = await conn.fetchrow("SELECT id, snapshot FROM catalog_versions ORDER BY loaded_at DESC LIMIT 1")
    return (str(row["id"]), row["snapshot"]) if row else None
