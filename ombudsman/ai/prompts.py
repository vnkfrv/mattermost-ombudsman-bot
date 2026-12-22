"""
Тексты для MagnitGPT. Начало чата обращения неизменно: системная инструкция и выдержка
каталога (это позволяет шлюзу кэшировать префикс). Каждый этап — отдельное сообщение
пользователя с заголовком «ЭТАП: …», данными в JSON и схемой ответа.
"""

import json

SYSTEM = """Ты — модуль разбора обращений сотрудников компании в боте приёма жалоб, благодарностей, предложений и вопросов.
Ты не общаешься с сотрудником напрямую: бот задаёт вопросы сам, а ты разбираешь текст и возвращаешь данные.

Правила:
1. Отвечай только одним JSON-объектом по схеме текущего этапа, без пояснений и без markdown.
2. Используй только факты из сообщений сотрудника. Ничего не придумывай. Если факта нет — не заполняй.
3. Цитата — точный фрагмент сообщения сотрудника, скопированный символ в символ (можно сократить по краям, нельзя менять слова).
4. Коды — только из каталога. У одной проблемы один код — наиболее подходящий. Если подходящего нет — code: null.
5. Разные типы нарушений — разные проблемы, даже при одном ведомстве. Повторы одного типа с теми же участниками — одна проблема.
6. Вид темы: complaint (жалоба), thanks (благодарность), suggestion (предложение), question (вопрос без нарушения, например о сроках выплат),
   doc_order (просит заказать справку или документ для себя без жалобы), personal (просит чужие личные сведения либо справку
   или услугу за другого человека; рассказ свидетеля о нарушении — это complaint), offtopic (не рабочая тема).
7. Угроза: current — угроза жизни или здоровью сотрудника происходит сейчас; unclear — нельзя понять, есть ли она сейчас;
   none — угрозы нет или речь о прошлом событии. Отрицание, цитата чужих слов и прошлое событие — не current.
8. Пересказ действий других людей начинай со слов «С ваших слов,». Пиши нейтрально, без оценок, на русском языке.
9. Грубость сотрудника не смягчай: смысл передавай как есть, цитаты — дословно.
10. Если сотрудник пишет не на русском: title, restatement, summary и text пиши на русском, а поля с окончанием _user —
   то же самое на языке сотрудника. Цитату не переводи, её перевод на русский клади в translation. Для русского языка
   поля _user и translation не заполняй.
11. Код выбирай среди типов того же вида, что и тема.
12. В данных этапа передаются только новые сообщения. Прежние есть выше в этом чате: учитывай их и ссылайся на них по id.
   Если у сообщения есть replaces, сотрудник исправил прежний текст — старая версия больше не верна. deleted — сообщение удалено."""


def catalog_message(snapshot: dict) -> str:
    lines = ["КАТАЛОГ ТИПОВ (код | вид | название | признаки | ключевые слова):"]
    for code, t in sorted(snapshot["types"].items(), key=lambda kv: kv[1]["tid"]):
        parts = [code, t["kind"], t["name"]]
        if t.get("indicators"):
            parts.append(t["indicators"][:200])
        if t.get("keywords"):
            parts.append(", ".join(t["keywords"]))
        lines.append(" | ".join(parts))
    if snapshot.get("regulations"):
        lines.append("")
        lines.append("РЕГЛАМЕНТЫ ДЛЯ ВОПРОСОВ БЕЗ НАРУШЕНИЯ (ID | тема | ключевые слова):")
        for rid, r in snapshot["regulations"].items():
            lines.append(f"{rid} | {r['topic']} | {r['keywords']}")
    lines.append("")
    lines.append("Запомни каталог. Дальше будут этапы разбора одного обращения. Сейчас ответь {\"ok\": true}.")
    return "\n".join(lines)


def _stage(name: str, task: str, data: dict, schema: str) -> str:
    return (f"ЭТАП: {name}\n{task}\n\nДАННЫЕ:\n{json.dumps(data, ensure_ascii=False)}\n\n"
            f"Ответ — только JSON по схеме:\n{schema}")


_TOPIC = ('{"tid": "t1", "kind": "complaint|thanks|suggestion|question|doc_order|personal|offtopic", '
          '"title": "Короткое название, до 5 слов", "title_user": "", "restatement": "С ваших слов, ...", "restatement_user": "", '
          '"code": "7.А или null", "code_candidates": ["7.А"], '
          '"quotes": [{"message": "m1", "text": "точная цитата", "translation": ""}], '
          '"persons": [{"label": "директор", "name": "ФИО или пусто", "role": "должность или пусто"}], '
          '"episodes": [{"label": "толкнул 9 декабря"}], "regulation": "R001 или null", "danger": "none|unclear|current"}')
_SCOPES = (" persons — люди, на действия которых жалуется сотрудник, если их несколько: каждый отдельно, имена и должности разных "
           "людей не склеивай. episodes — отдельные случаи одной проблемы, если их несколько; повторное упоминание того же случая "
           "не новый эпизод. Если участник или эпизод один, оставь список пустым.")


def analysis(messages: list[dict], emergency: bool, removed: list[str] | None = None) -> str:
    task = ("Первичный разбор описания. Выдели самостоятельные темы, определи вид и код каждой, "
            "приведи 1–3 точные цитаты, оцени угрозу для каждой темы и в целом, определи язык сотрудника. "
            "Для вопроса без нарушения укажи подходящий регламент или null." + _SCOPES)
    data: dict = {"messages": messages}
    if removed:
        task += " Темы из removed сотрудник уже убрал из списка — не возвращай их."
        data["removed"] = removed
    if emergency:
        task += " Сотрудник нажал кнопку «У меня экстренное обращение»: особенно внимательно оцени текущую угрозу."
    schema = '{"language": "ru", "danger": "none|unclear|current", "danger_reason": "кратко", "topics": [' + _TOPIC + ']}'
    return _stage("analysis", task, data, schema)


def reconcile(problems: list[dict], messages: list[dict], translate: dict | None = None) -> str:
    task = ("Сверка с вопросниками. Для каждого вопроса каждой проблемы: если ответ однозначно есть в сообщениях "
            "и относится именно к этой проблеме (и к указанному в about участнику или эпизоду) — state answered, value и точная "
            "цитата-источник. Если у вопроса есть условие и оно точно не выполняется — state not_applicable с причиной; вопрос с "
            "условием «всегда» неприменимым не бывает. Если не уверен, вопрос не упоминай — бот задаст его сам. "
            "Отдельно укажи общие факты: если несколько проблем — одна история, у них одна дата, одно место или один человек. "
            "Если само значение ещё не названо, оставь value пустым. Не объединяй несвязанные ситуации. "
            "Оцени текущую угрозу по перечисленным проблемам.")
    data: dict = {"problems": problems, "messages": messages}
    schema = ('{"answers": [{"pid": "p1", "qid": "EVENT_DATE", "state": "answered|not_applicable", '
              '"value": "9 декабря после смены", "message": "m1", "quote": "точная цитата", "reason": "для not_applicable"}], '
              '"shared": [{"role": "Дата события|Место события|Участник", "pids": ["p1", "p2"], "value": "значение или пусто"}], '
              '"danger": "none|unclear|current", "danger_pid": "p1 или null"')
    if translate:
        task += (f" Язык сотрудника — {translate['language']}. Переведи на него все строки из translate: ключи, порядок "
                 "вариантов и подстановки в фигурных скобках сохрани без изменений.")
        data["translate"] = translate
        schema += ', "translations": {"texts": {"КЛЮЧ": "перевод"}, "buttons": {"КЛЮЧ": ["перевод"]}, ' \
                  '"questions": {"qid": "перевод"}, "options": {"qid": ["перевод"]}}'
    return _stage("reconcile", task, data, schema + "}")


def review(round_no: int, max_rounds: int, problems: list[dict], new_messages: list[dict]) -> str:
    task = (f"Проверка после свободного дополнения, раунд {round_no} из {max_rounds}. Предложи уточняющие вопросы "
            "только там, где без них специалисту не разобраться, — по конкретной проблеме и с причиной. Не повторяй "
            "заданные вопросы, известные факты и вопросы, на которые сотрудник ответил «неизвестно» или отказался отвечать. "
            "Не спрашивай ФИО, телефон, должность и место работы самого сотрудника. Если в новых сообщениях появилась отдельная "
            "новая тема — верни её в new_topics. Если сведения противоречат друг другу — опиши это в contradictions. "
            "Оцени текущую угрозу только по перечисленным проблемам. Если уточнять нечего — пустой список." + _SCOPES)
    schema = ('{"questions": [{"pid": "p1", "text": "Вопрос сотруднику", "text_user": "", "reason": "зачем"}], '
              '"new_topics": [{"title": "...", "title_user": "", "kind": "complaint", "code": "7.А или null", '
              '"restatement": "С ваших слов, ...", "restatement_user": "", '
              '"quotes": [{"message": "m5", "text": "точная цитата", "translation": ""}], "persons": [], "episodes": []}], '
              '"contradictions": [{"pid": "p1", "text": "что с чем расходится"}], '
              '"danger": "none|unclear|current", "danger_pid": "p1 или null"}')
    return _stage("review", task, {"problems": problems, "new_messages": new_messages}, schema)


def summaries(problems: list[dict], messages: list[dict]) -> str:
    task = ("Сводки и итоговое типирование. Для каждой проблемы: нейтральная суть со слов сотрудника "
            "(начни «С ваших слов,», 1–4 предложения, только факты из сообщений и ответов, предположения не выдавай за "
            "установленные факты), 1–3 точные цитаты из сообщений сотрудника и один окончательный код. "
            "Если код определить нельзя — null и manual_reason. Если у проблемы есть changed, прежнее значение old больше не верно: "
            "в сути его быть не должно; instruction — новое уточнение сотрудника, учти его.")
    schema = ('{"problems": [{"pid": "p1", "summary": "С ваших слов, ...", "official": "Со слов сотрудника, ...", "summary_user": "", '
              '"quotes": [{"message": "m1", "text": "точная цитата", "translation": ""}], '
              '"code": "7.А или null", "manual_reason": null}]}')
    return _stage("summaries", task, {"problems": problems, "messages": messages}, schema)


def edit_list(instruction: str, current: list[dict], messages: list[dict], removed: list[str] | None = None) -> str:
    task = ("Сотрудник правит список проблем, который составил бот. Учти его указание и верни полный новый список "
            "тем по схеме первичного разбора. У сохранившихся тем оставь прежний tid, новым дай новый. Убранное сотрудником "
            "(в том числе темы из removed) не возвращай." + _SCOPES)
    data = {"instruction": instruction, "current": current, "removed": removed or [], "messages": messages}
    schema = '{"language": "ru", "danger": "none|unclear|current", "danger_reason": "", "topics": [' + _TOPIC + ']}'
    return _stage("edit_list", task, data, schema)


def edit_card(problem: dict) -> str:
    task = ("Сведения по проблеме изменились. Пересобери её суть и цитаты по тем же правилам. Прежнее значение из changed "
            "больше не верно: в сути его быть не должно. official — та же суть от третьего лица, начни «Со слов сотрудника,». "
            "code — если после правки подходит другой тип каталога, его код, иначе null.")
    schema = ('{"summary": "С ваших слов, ...", "official": "Со слов сотрудника, ...", "summary_user": "", '
              '"quotes": [{"message": "m1", "text": "точная цитата", "translation": ""}], "code": null}')
    return _stage("edit_card", task, {"problem": problem}, schema)
