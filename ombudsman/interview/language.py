"""
Язык сотрудника (решение 3.19). Разбор определяет язык, вызов сверки один раз переводит тексты
бота и вопросы каталога. Перевод хранится в сессии и вопросах, при сбое показывается русский текст.
Строка без нужных подстановок или с другим числом вариантов отбрасывается: русский текст надёжнее.
"""

import re

from .. import texts

RU = "ru"
# Реплики, которые возможны после сверки. Более ранние показываются по-русски: перевода ещё нет.
KEYS = (
    "ABOUT_EPISODE", "ABOUT_PERSON", "ASK_EDIT_NUMBER", "ASK_EDIT_PROFILE", "ASK_NEW_VALUE", "CANCELLED_NOTICE", "CANCEL_ONLY",
    "CARD_ADDITION_CHECK", "CARD_CHANGED", "CHECK_DANGER", "CHECK_DANGER_REPEAT", "CHOICE_HINT", "CRITICAL_112", "CRITICAL_PHONE",
    "DATE_HINT", "DESCRIPTION_APPENDED", "DESCRIPTION_TOO_LONG", "DRAFT_CONTINUE", "DRAFT_LAST_WARNING", "DRAFT_STOPPED",
    "DRAFT_WARNING", "BUTTONS_EXPIRED", "EDIT_DESCRIPTION", "EDIT_FILES", "EMERGENCY_FOLLOWUP", "EMERGENCY_PHONE_KNOWN",
    "EMERGENCY_REGISTERED", "EMERGENCY_REGISTERED_OFFHOURS", "EXTRA_PROGRESS", "FIELD_NAMES", "FILES_EDIT", "FILE_BLOCKED",
    "FILE_HINT", "FILE_LIMIT", "FILE_REASON_CHECK", "FILE_REASON_SIZE", "FILE_REASON_TOTAL", "FILE_REASON_TYPE", "FILE_SCOPE",
    "FOLLOWUP", "FOLLOWUP_FINISHED", "FREE_ADDITION", "FREE_HINT", "FROM_PROFILE", "INFO_FORWARDED", "INFO_NO_ANSWER",
    "INVALID_DATE", "INVALID_ITEM_NUMBER", "INVALID_NUMBER", "INVALID_PHONE", "LAST_SUMMARY_HINT", "MANUAL_REVIEW",
    "NEW_TOPIC_FOUND", "NO_FILES", "PHONE", "PHONE_PREVIOUS", "PHONE_REQUIRED", "PLACE_HINT", "POSITION", "PROBLEM_LABEL",
    "PROBLEM_START", "PROFILE_CHECK", "PROFILE_INACCURACY", "PROGRESS", "REGISTERED", "SAME_DATE_CHECK", "SAME_PERSON_CHECK",
    "SAME_PLACE_CHECK", "SHARED_EVENTS", "SHARED_EVENTS_IN", "STALE_ACTION", "SUGGESTION_SENT", "SUMMARY", "TEXT_HINT",
    "THANKS_SENT", "UNIT_FORMAT", "UNIT_FORMAT_OTHER", "UNKNOWN_DEFAULT", "VALUE_FILES", "VALUE_REFUSED", "VALUE_UNKNOWN",
    "VOICE_NO_TEXT", "WITHDRAW_CHECK", "WORKPLACE", "YES_NO_HINT",
)
CARD = re.compile(r"^(.*?)\{problem_label\}(.*?)\{summary\}(.*?)«\{quotes\}»(.*?)\{answers\}(.*?)\{attachments\}(.*)$", re.S)


def _fields(text: str) -> set:
    return set(re.findall(r"\{\w+\}", text))


def request(language: str, instances: list[dict], with_texts: bool) -> dict | None:
    """Что перевести в вызове сверки. None — сотрудник пишет по-русски."""
    if language == RU:
        return None
    out: dict = {"language": language, "texts": {}, "buttons": {}, "questions": {}, "options": {}}
    if with_texts:
        for key in KEYS:
            out["texts"][key] = texts.t(key)
            if texts.buttons(key) and texts.buttons(key) != ["—"]:
                out["buttons"][key] = texts.buttons(key)
    for inst in instances:
        qid = inst["question_ext_id"] or f"F{inst['position']}"
        out["questions"][qid] = inst["prompt_snapshot"]
        if inst["answer_options"]:
            out["options"][qid] = list(inst["answer_options"])
    return out


def clean(asked: dict, got) -> dict:
    """Только пригодные переводы: подстановки на месте, число кнопок и вариантов прежнее."""
    got = got if isinstance(got, dict) else {}
    out: dict = {}
    for part in ("texts", "questions"):
        rows = got.get(part) if isinstance(got.get(part), dict) else {}
        out[part] = {k: rows[k].strip() for k, source in asked[part].items()
                     if isinstance(rows.get(k), str) and rows[k].strip() and _fields(rows[k]) == _fields(source)}
    if "SUMMARY" in out["texts"] and not CARD.match(out["texts"]["SUMMARY"]):
        del out["texts"]["SUMMARY"]
    for part in ("buttons", "options"):
        rows = got.get(part) if isinstance(got.get(part), dict) else {}
        out[part] = {k: [x.strip() for x in rows[k]] for k, source in asked[part].items()
                     if isinstance(rows.get(k), list) and len(rows[k]) == len(source)
                     and all(isinstance(x, str) and x.strip() for x in rows[k])}
    return out


def text(tr: dict | None, key: str, **kw) -> str:
    template = ((tr or {}).get("texts") or {}).get(key)
    return texts.t(key, **kw) if template is None else texts.fill(template, kw)


def buttons(tr: dict | None, key: str) -> list[str]:
    return ((tr or {}).get("buttons") or {}).get(key) or texts.buttons(key)
