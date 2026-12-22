"""
Проверка ответов модели кодом (V3/02 §3): JSON по схеме этапа, коды — из снимка каталога,
цитаты — точные подстроки исходных сообщений (различия допускаются только в пробелах и «ё»).
Каждая функция проверки возвращает (результат, "") или (None, причина). На повторе (final=True)
ненайденная цитата и лишний факт не отвергают весь ответ: цитата отбрасывается, проблема получает
отметку ручного разбора, вопрос без источника бот задаёт сам (решения 3.2, 3.6).
"""

import json
import re

KINDS = {"complaint", "thanks", "suggestion", "question", "doc_order", "personal", "offtopic"}
MAIN_KINDS = {"complaint", "thanks", "suggestion", "question"}
DANGER = {"none", "unclear", "current"}


def norm(text: str) -> str:
    """Для сравнения цитат: пробелы схлопнуты, ё = е, регистр не важен."""
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def words(kind, text) -> str:
    """Пересказ жалобы всегда от лица сотрудника: «С ваших слов, …» (решение 15)."""
    text = str(text or "").strip()
    if kind != "complaint" or not text or norm(text).startswith("с ваших слов"):
        return text
    return "С ваших слов, " + text[0].lower() + text[1:]


def official(kind, text, given="") -> str:
    """Та же суть для получателя — от третьего лица (решение 3.6): «Со слов сотрудника, …»."""
    given = str(given or "").strip()
    text = given or str(text or "").strip()
    text = re.sub(r"^[Сс] ваших слов", "Со слов сотрудника", text)
    if kind != "complaint" or not text or norm(text).startswith("со слов сотрудника"):
        return text
    return "Со слов сотрудника, " + text[0].lower() + text[1:]


def extract_json(content: str):
    text = (content or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("в ответе нет JSON-объекта")
    return json.loads(text[start:end + 1])


def _normalized_map(source: str) -> tuple[str, list[int]]:
    """Нормализованный текст и позиция каждого его символа в исходнике."""
    chars, index = [], []
    space = False
    for i, ch in enumerate(source):
        if ch.isspace():
            space = bool(chars)
            continue
        if space:
            chars.append(" ")
            index.append(i - 1)
            space = False
        low = ch.lower()
        chars.append("е" if low == "ё" else low if len(low) == 1 else ch)
        index.append(i)
    return "".join(chars), index


def find_quote(quote: str, messages: dict[str, str], message_id: str | None = None) -> tuple[str, int, int] | None:
    """(id сообщения, начало, конец) цитаты в исходном тексте или None."""
    q = norm(quote)
    if len(q) < 3:
        return None
    ids = ([message_id] if message_id in messages else []) + [m for m in messages if m != message_id]
    for mid in ids:
        normalized, index = _normalized_map(messages[mid])
        pos = normalized.find(q)
        if pos >= 0:
            return mid, index[pos], index[pos + len(q) - 1] + 1
    return None


def _quotes(items, messages, errors, where, final=False) -> tuple[list, bool]:
    """Проверенные цитаты и признак «часть отброшена»."""
    out, dropped = [], False
    for q in items if isinstance(items, list) else []:
        text = q.get("text") if isinstance(q, dict) else None
        found = find_quote(text, messages, q.get("message")) if isinstance(text, str) else None
        if not found:
            dropped = True
            if not final:
                errors.append(f"{where}: цитаты «{str(text)[:60]}» нет в сообщениях сотрудника")
            continue
        mid, start, end = found
        out.append({"message": mid, "start": start, "end": end, "text": messages[mid][start:end],
                    "translation": str(q.get("translation") or "")})
    return out[:3], dropped


def _load(content: str) -> tuple[dict | None, str]:
    try:
        data = extract_json(content)
    except (ValueError, json.JSONDecodeError) as e:
        return None, f"неверный JSON: {e}"
    return data, ""


def _items(data: dict, key: str) -> list[dict]:
    value = data.get(key)
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _code(entry: dict, kind, codes, errors, where, final) -> str | None:
    """Один код из снимка, того же вида, что и тема (решения 3.5, 3.8). codes — множество или {код: вид}."""
    code = entry.get("code")
    if isinstance(code, list):
        errors.append(f"{where}: у проблемы один код, не массив")
        return None
    if code is None:
        return None
    if code not in codes:
        errors.append(f"{where}: кода {code!r} нет в каталоге")
        return None
    if isinstance(codes, dict) and kind in MAIN_KINDS and codes[code] != kind:
        if not final:
            errors.append(f"{where}: код {code} относится к виду {codes[code]}, а не {kind}")
        return None
    return code


def _scopes(items, prefix: str) -> list[dict]:
    """Участники или эпизоды темы. Один элемент области не создаёт — вопрос и так один."""
    out = []
    for x in items if isinstance(items, list) else []:
        label = str(x.get("label") or x.get("name") or x.get("role") or "").strip() if isinstance(x, dict) else ""
        if label and label.lower() not in {o["label"].lower() for o in out}:
            out.append({"key": f"{prefix}{len(out) + 1}", "label": label[:60], "name": str(x.get("name") or ""),
                        "role": str(x.get("role") or "")})
    return out[:5] if len(out) > 1 else []


def _danger(data: dict, errors: list) -> str:
    value = data.get("danger", "none")
    if value not in DANGER:
        errors.append("danger: none, unclear или current")
    return value


def analysis(content: str, codes, regulations: set, messages: dict[str, str], final: bool = False):
    data, error = _load(content)
    if data is None:
        return None, error
    errors = []
    if data.get("danger") not in DANGER:
        errors.append("danger: none, unclear или current")
    if not isinstance(data.get("topics"), list):
        return None, "нет массива topics"
    out = []
    for i, t in enumerate(data["topics"], 1):
        where = f"тема {i}"
        if not isinstance(t, dict):
            errors.append(f"{where}: не объект")
            continue
        kind = t.get("kind")
        if kind not in KINDS:
            errors.append(f"{where}: неизвестный вид {kind!r}")
        reg = t.get("regulation")
        if reg is not None and reg not in regulations:
            errors.append(f"{where}: регламента {reg!r} нет")
        quotes, dropped = _quotes(t.get("quotes"), messages, errors, where, final)
        candidates = t.get("code_candidates")
        out.append({"tid": str(t.get("tid") or f"t{i}"), "kind": kind, "code": _code(t, kind, codes, errors, where, final),
                    "code_candidates": [c for c in candidates if isinstance(c, str) and c in codes]
                    if isinstance(candidates, list) else [],
                    "title": str(t.get("title") or "")[:80], "title_user": str(t.get("title_user") or "")[:80],
                    "restatement": words(kind, t.get("restatement")), "restatement_user": str(t.get("restatement_user") or ""),
                    "quotes": quotes, "quote_failed": dropped, "regulation": reg,
                    "persons": _scopes(t.get("persons"), "a"), "episodes": _scopes(t.get("episodes"), "e"),
                    "danger": t.get("danger") if t.get("danger") in DANGER else "none"})
    if errors:
        return None, "; ".join(errors[:6])
    return {"language": str(data.get("language") or "ru").lower()[:5], "danger": data["danger"],
            "danger_reason": str(data.get("danger_reason") or ""), "topics": out}, ""


def reconcile(content: str, pids: dict[str, set], messages: dict[str, str], final: bool = False):
    data, error = _load(content)
    if data is None:
        return None, error
    errors, answers, shared = [], [], []
    for i, a in enumerate(_items(data, "answers"), 1):
        pid, qid = a.get("pid"), a.get("qid")
        if pid not in pids or qid not in pids[pid]:
            if not final:
                errors.append(f"ответ {i}: нет вопроса {qid} у проблемы {pid}")
            continue
        state = a.get("state")
        if state not in ("answered", "not_applicable"):
            if not final:
                errors.append(f"ответ {i}: state answered или not_applicable")
            continue
        entry = {"pid": pid, "qid": qid, "state": state, "value": str(a.get("value") or "").strip(),
                 "reason": str(a.get("reason") or "")}
        if state == "answered":
            found = find_quote(a.get("quote") or "", messages, a.get("message"))
            if not found or not entry["value"]:
                if not final:
                    errors.append(f"ответ {i}: источник «{str(a.get('quote'))[:60]}» не найден в сообщениях")
                continue
            entry["message"], entry["quote"] = found[0], messages[found[0]][found[1]:found[2]]
        answers.append(entry)
    for i, s in enumerate(_items(data, "shared"), 1):
        group = [p for p in s.get("pids") or [] if p in pids]
        if len(set(group)) < 2 or s.get("role") not in ("Дата события", "Место события", "Участник"):
            if not final:
                errors.append(f"общий факт {i}: нужны роль и не меньше двух проблем")
            continue
        shared.append({"role": s["role"], "pids": list(dict.fromkeys(group)), "value": str(s.get("value") or "").strip()})
    danger = _danger(data, errors)
    if errors:
        return None, "; ".join(errors[:6])
    tr = data.get("translations") if isinstance(data.get("translations"), dict) else {}
    return {"answers": answers, "shared": shared, "translations": tr, "danger": danger,
            "danger_pid": data.get("danger_pid") if data.get("danger_pid") in pids else None}, ""


def review(content: str, pids: set, codes, messages: dict[str, str], final: bool = False):
    data, error = _load(content)
    if data is None:
        return None, error
    errors, questions, topics = [], [], []
    for i, q in enumerate(_items(data, "questions"), 1):
        if q.get("pid") not in pids or not str(q.get("text") or "").strip():
            if not final:
                errors.append(f"уточнение {i}: нужна проблема и текст вопроса")
            continue
        questions.append({"pid": q["pid"], "text": str(q["text"]).strip(), "text_user": str(q.get("text_user") or "").strip(),
                          "reason": str(q.get("reason") or "")})
    for i, t in enumerate(_items(data, "new_topics"), 1):
        where = f"новая тема {i}"
        if t.get("kind") not in MAIN_KINDS:
            if not final:
                errors.append(f"{where}: неизвестный вид {t.get('kind')!r}")
            continue
        quotes, dropped = _quotes(t.get("quotes"), messages, errors, where, final)
        topics.append({"title": str(t.get("title") or "")[:80], "title_user": str(t.get("title_user") or "")[:80],
                       "kind": t["kind"], "code": _code(t, t["kind"], codes, errors, where, final),
                       "restatement": words(t["kind"], t.get("restatement")),
                       "restatement_user": str(t.get("restatement_user") or ""), "quotes": quotes, "quote_failed": dropped,
                       "persons": _scopes(t.get("persons"), "a"), "episodes": _scopes(t.get("episodes"), "e")})
    contradictions = [{"pid": c["pid"], "text": str(c["text"]).strip()} for c in _items(data, "contradictions")
                      if c.get("pid") in pids and str(c.get("text") or "").strip()]
    danger = _danger(data, errors)
    if errors:
        return None, "; ".join(errors[:6])
    return {"questions": questions, "new_topics": topics, "contradictions": contradictions, "danger": danger,
            "danger_pid": data.get("danger_pid") if data.get("danger_pid") in pids else None}, ""


def _has_stale(summary: str, stale: str) -> bool:
    return len(norm(stale)) >= 3 and norm(stale) in norm(summary)


def summaries(content: str, pids, codes, messages: dict[str, str], final: bool = False, stale: str = ""):
    """pids — множество или {проблема: вид}: по виду жалоба получает «С ваших слов» и код своего вида.
    stale — прежнее значение исправленного общего ответа: в новой сути его быть не должно."""
    data, error = _load(content)
    if data is None:
        return None, error
    kinds = pids if isinstance(pids, dict) else {}
    errors, out = [], {}
    for i, p in enumerate(_items(data, "problems"), 1):
        pid, where = p.get("pid"), f"сводка {i}"
        if pid not in pids:
            if not final:
                errors.append(f"{where}: неизвестная проблема {pid}")
            continue
        summary = words(kinds.get(pid), p.get("summary"))
        if not summary:
            errors.append(f"{where}: пустая сводка")
            continue
        if _has_stale(summary, stale):
            errors.append(f"{where}: в сути осталось прежнее значение «{stale[:60]}»")
            continue
        quotes, dropped = _quotes(p.get("quotes"), messages, errors, where, final)
        out[pid] = {"summary": summary, "official": official(kinds.get(pid), summary, p.get("official")), "summary_user": str(p.get("summary_user") or "").strip(), "quotes": quotes,
                    "quote_failed": dropped, "code": _code(p, kinds.get(pid), codes, errors, where, final),
                    "manual_reason": str(p.get("manual_reason") or "")}
    missing = set(pids) - set(out)
    if missing and not errors:
        errors.append("нет сводок для " + ", ".join(sorted(missing)))
    if errors:
        return None, "; ".join(errors[:6])
    return {"problems": out}, ""


def card(content: str, messages: dict[str, str], codes=(), kind: str = "", stale: str = "", final: bool = False):
    """codes — допустимые коды: правка описания может сменить тип (T83). stale — прежнее значение исправленного ответа: в новой сути его быть не должно (A22-06)."""
    data, error = _load(content)
    if data is None:
        return None, error
    summary = words(kind, data.get("summary"))
    if not summary:
        return None, "пустая сводка"
    if _has_stale(summary, stale):
        return None, f"в сути осталось прежнее значение «{stale[:60]}»"
    errors: list[str] = []
    quotes, dropped = _quotes(data.get("quotes"), messages, errors, "сводка", final)
    code = _code(data, kind, codes, errors, "сводка", final)
    if errors:
        return None, "; ".join(errors)
    return {"summary": summary, "official": official(kind, summary, data.get("official")), "summary_user": str(data.get("summary_user") or "").strip(), "quotes": quotes,
            "quote_failed": dropped, "code": code, "manual_reason": ""}, ""
