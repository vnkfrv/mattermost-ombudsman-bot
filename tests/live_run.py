"""
Живая проверка этапа 1 на одноразовом Tag (стенд поднимает tests/live_stand.sh up).
Запускает поддельный шлюз MagnitGPT и бот процессами из копии папки, затем от имени
сотрудников tester…tester4 пишет боту в ЛС и нажимает кнопки через API сервера — тем же путём,
что и клиент: POST /posts/{id}/actions/{action}, сервер вызывает /button бота. Сценарии разных
сотрудников идут одновременно, перезапуск бота — после них.

  LIVE_DIR=<папка стенда> python tests/live_run.py            — всё
  LIVE_DIR=<папка стенда> python tests/live_run.py restart    — только перезапуск бота и защита кнопок
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

DIR = os.environ["LIVE_DIR"]
CFG = json.load(open(os.path.join(DIR, "live.json")))
BOT_DIR = os.path.join(DIR, "bot")
API = CFG["url"] + "/api/v4"
ENV = {**os.environ, "OMBUDSMAN_ENV_FILE": os.path.join(BOT_DIR, ".env")}
OK, FAIL = [], []
LINES = threading.local()
NUMBER = re.compile(r"ОБР-\d{6}")
DETAIL = ("Я работаю кассиром в магазине в Казани на Лесной, 12. 9 декабря после смены в подсобке нашего магазина "
          "директор толкнул меня и ударил по плечу. Такое случилось впервые. Это видела кассир Лена. Сейчас я в безопасности.\n\n"
          "Ещё я видел, как наш грузчик вынес через служебный выход две коробки кофе из запасов магазина и положил их в "
          "багажник машины. Не знаю, было ли у него разрешение.\n\n"
          "И с 2 декабря жду справку о зарплате за сентябрь, октябрь и ноябрь. Подал одну заявку в Help, она до сих пор "
          "открыта. Исполнитель не указан. Прошу разобраться с задержкой, повторно заказывать справку не надо.")


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    LINES.out.append(("  ✓ " if cond else "  ✗ ") + name + ("" if cond or not detail else f" — {detail}"))


def start(cmd, log_name, health=None):
    log = open(os.path.join(DIR, log_name), "a")
    proc = subprocess.Popen(cmd, cwd=BOT_DIR, env=ENV, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(60):
        time.sleep(0.5)
        if proc.poll() is not None:
            sys.exit(f"Процесс {cmd} не запустился, лог: {log_name}")
        if health is None:
            return proc
        try:
            if requests.get(health, timeout=1).ok:
                time.sleep(2)  # websocket подключается после HTTP
                return proc
        except requests.RequestException:
            pass
    proc.kill()
    sys.exit(f"Нет ответа {health}, лог: {log_name}")


def stop(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    return proc.returncode


class Tester:
    def __init__(self, username: str):
        r = requests.post(API + "/users/login", json={"login_id": username, "password": CFG["password"]}, timeout=10)
        r.raise_for_status()
        self.h = {"Authorization": "Bearer " + r.headers["Token"]}
        self.me = r.json()["id"]
        bot = self.get("/users/username/call_center_bot")["id"]
        self.channel = self.post("/channels/direct", [self.me, bot])["id"]
        self.bot = bot
        self.seen: set[str] = set(self.posts())
        self.last = ""  # последний пост сотрудника

    def get(self, path):
        r = requests.get(API + path, headers=self.h, timeout=60)
        r.raise_for_status()
        return r.json()

    def post(self, path, body):
        r = requests.post(API + path, headers=self.h, json=body, timeout=60)
        r.raise_for_status()
        return r.json()

    def posts(self) -> dict:
        data = self.get(f"/channels/{self.channel}/posts?per_page=200")
        return {pid: data["posts"][pid] for pid in reversed(data["order"])}

    def wait(self, quiet=1.5, timeout=25) -> list[str]:
        """Новые сообщения бота (по id, а не по часам): ждём, пока поток не затихнет."""
        start, last_new, new = time.time(), None, []
        while time.time() - start < timeout:
            for pid, p in self.posts().items():
                if pid not in self.seen and p["user_id"] == self.bot:
                    self.seen.add(pid)
                    new.append(p["message"])
                    last_new = time.time()
            if last_new and time.time() - last_new > quiet:
                break
            time.sleep(0.4)
        return new

    def send(self, text, files=(), **kw):
        p = self.post("/posts", {"channel_id": self.channel, "message": text, "file_ids": list(files)})
        self.seen.add(p["id"])
        self.last = p["id"]
        return self.wait(**kw)

    def upload(self, name: str, data: bytes) -> str:
        r = requests.post(API + "/files", headers=self.h, data={"channel_id": self.channel}, files={"files": (name, data)}, timeout=15)
        r.raise_for_status()
        return r.json()["file_infos"][0]["id"]

    def edit(self, post_id, text, **kw):
        requests.put(API + f"/posts/{post_id}/patch", headers=self.h, json={"message": text}, timeout=10).raise_for_status()
        return self.wait(**kw)

    def delete(self, post_id, **kw):
        requests.delete(API + f"/posts/{post_id}", headers=self.h, timeout=60).raise_for_status()
        return self.wait(**kw)

    def keyboard(self):
        for pid, p in reversed(list(self.posts().items())):
            acts = [a for att in (p.get("props") or {}).get("attachments") or [] for a in att.get("actions") or []]
            if p["user_id"] == self.bot and acts:
                return pid, p["message"], acts
        return None, "", []

    def labels(self):
        return [a["name"] for a in self.keyboard()[2]]

    def press(self, label, **kw):
        pid, _, acts = self.keyboard()
        act = next((a for a in acts if a["name"] == label), None)
        if act is None:
            raise AssertionError(f"нет кнопки «{label}»: {[a['name'] for a in acts]}")
        self.post(f"/posts/{pid}/actions/{act['id']}", {})
        return self.wait(**kw)

    def keyboards(self) -> int:
        return sum(1 for p in self.posts().values() if p["user_id"] == self.bot
                   and any(att.get("actions") for att in (p.get("props") or {}).get("attachments") or []))


def answer_questions(t: Tester):
    answers = {"Укажите ФИО": "Громов Павел Викторович", "Когда произошло": "8 декабря, около 19:30",
               "В каком состоянии": "Не знаю", "единичный": "Один раз", "Кто мог наблюдать": "Охранник Денис",
               "предыдущем обращении": "Только автоматическое письмо"}
    for _ in range(30):
        _, text, _ = t.keyboard()
        labels = t.labels()
        if "Всё указано верно?" in text:
            return True
        if "Дополнений нет" in labels:
            t.press("Дополнений нет")
        elif "Материалов нет" in labels:
            t.press("Материалов нет")
        else:
            key = next((k for k in answers if k in text), None)
            if key:
                t.send(answers[key])
            elif "Мне неизвестно" in labels:
                t.press("Мне неизвестно")
            elif labels:
                t.press(labels[0])
            else:
                t.send("Не знаю")
    return False


def fill_profile(t: Tester):
    for _ in range(10):
        labels = t.labels()
        if "Данные верны" in labels:
            return True
        last = list(t.posts().values())[-1]["message"]
        if "Другой номер" in labels:
            t.press("Да")
        elif "ММ" in labels:
            t.press("ММ")
        else:
            t.send("+7 900 123-45-67" if "телефон" in last.lower() else "Казань, Лесная, 12")
    return False


def scenario_detailed(t: Tester):
    LINES.out.append("\n══ Подробное описание из трёх проблем (диалог 10)")
    out = t.send("Здравствуйте!")
    check("приветствие с красной кнопкой", out and "Опишите" in out[-1] and t.labels() == ["У меня экстренное обращение"],
          str(out))
    out = t.send(DETAIL)
    check("подробное описание принято", out and "подробно" in out[-1], str(out))
    check("одна клавиатура на экране", t.keyboards() == 1, str(t.keyboards()))
    out = t.press("Я всё написал", quiet=2.5)
    check("нажатая кнопка: пост отредактирован, кнопки сняты",
          any("✓ Я всё написал" in p["message"] and not (p.get("props") or {}).get("attachments")
              for p in t.posts().values()))
    check("список из трёх проблем", out and "трёх проблемах" in out[-1], str(out)[:300])
    out = t.press("Всё верно", quiet=2.5)
    check("общий факт места одним вопросом", out and "в одном месте" in out[-1], str(out)[:300])
    t.press("Да")
    check("опрос пройден до карточек", answer_questions(t))
    for _ in range(3):
        t.press("Подтвердить")
    check("анкета заполнена", fill_profile(t))
    out = t.press("Данные верны")
    check("обращение зарегистрировано", out and NUMBER.search(out[-1]) and "зарегистрировано" in out[-1], str(out))
    t.number = NUMBER.search(out[-1])[0]


def scenario_recent(t: Tester):
    LINES.out.append("\n══ Существующее обращение: запрос статуса")
    out = t.send("Добрый день")
    check("предложено существующее обращение", out and "существующее обращение" in out[-1], str(out))
    t.press("По существующему обращению")
    label = t.labels()[0] if t.labels() else ""
    check("в списке своё обращение, чужих нет", label.startswith(t.number) and len(t.labels()) == 1, str(t.labels()))
    t.press(label)
    out = t.press("Запросить статус")
    check("выбор проблемы из трёх", out and "Выберите проблему" in out[-1] and len(t.labels()) == 3, str(out))
    out = t.press(t.labels()[0])
    check("статус запрошен", out and "Запрос передан" in out[-1], str(out))


def scenario_emergency(t: Tester):
    LINES.out.append("\n══ Экстренное обращение")
    t.send("Привет")
    t.press("Создать новое")
    out = t.press("У меня экстренное обращение")
    check("подсказка 112", out and "112" in out[-1], str(out))
    out = t.send("Меня сейчас бьют на складе.", quiet=2.5)
    check("известный телефон предложен", out and "+7 900 123-45-67" in out[-1], str(out))
    out = t.press("Да")
    check("экстренное обращение зарегистрировано", out and "Экстренное обращение ОБР-" in out[0], str(out))
    out = t.send("Он ушёл, я в подсобке.")
    check("дополнение без ответа бота (уходит специалистам)", out == [], str(out))
    out = t.press("Завершить дополнение")
    check("дополнение завершено кнопкой", out and "Дополнение завершено" in out[-1], str(out))


def scenario_restart(t: Tester, bot):
    LINES.out.append("\n══ Перезапуск бота посреди оформления")
    t.send("Привет")
    if "Создать новое" in t.labels():
        t.press("Создать новое")
    t.send("Директор нахамил мне при всех.")
    code = stop(bot)
    check("бот остановился штатно", code == 0, str(code))
    t.post("/posts", {"channel_id": t.channel, "message": "Рядом стояла кассир Лена."})  # бот выключен
    bot = start([sys.executable, "-B", "-m", "ombudsman.main_user"], "bot.log", f"http://localhost:{CFG['bot_port']}/health")
    out = t.wait()
    check("сообщение, пришедшее без бота, принято после запуска", out and "Дополнение сохранено" in out[-1], str(out))
    check("клавиатура одна", t.keyboards() == 1, str(t.keyboards()))
    out = t.press("Я всё написал", quiet=2.5)
    check("после перезапуска оформление продолжилось", out and "одной проблеме" in out[-1], str(out))
    return bot


def scenario_security(t: Tester):
    LINES.out.append("\n══ Защита кнопок и состояние")
    r = requests.post(f"http://localhost:{CFG['bot_port']}/button",
                      json={"user_id": t.me, "context": {"action": "list", "sid": "x", "ver": "1", "v": "0", "_sig": "00"}},
                      timeout=5)
    check("поддельная подпись отклонена", "проверку подлинности" in r.json().get("ephemeral_text", ""), r.text)
    r = requests.get(f"http://localhost:{CFG['bot_port']}/health", timeout=5)
    check("/health отвечает 200", r.status_code == 200, str(r.status_code))


def scenario_edits_files(t: Tester):
    LINES.out.append("\n══ Правка и удаление сообщений, файлы")
    png, exe = t.upload("Скриншот.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64), t.upload("Фото.png", b"MZ" + b"0" * 64)
    t.send("Директор нахамил мне при всех.", files=[png])
    first = t.last
    out = t.send("Это было вчера.", files=[exe])
    check("программа под видом картинки не принята", any("Фото.png не принят" in m for m in out), str(out))
    second = t.last
    out = t.edit(first, "Директор накричал и нахамил мне при всех.")
    check("правка описания принята", out and "Дополнение сохранено" in out[-1], str(out))
    out = t.delete(second)
    check("удаление принято, клавиатура одна", out and t.keyboards() == 1, str(out))
    t.press("Я всё написал", quiet=2.5)
    t.press("Всё верно", quiet=2.5)
    for _ in range(25):
        if "К какой проблеме относится файл" in t.keyboard()[1]:
            break
        labels = t.labels()
        t.press(next(x for x in ("Мне неизвестно", "Материалов нет", "Дополнений нет") if x in labels))
    check("про ранний файл спросил сам бот", "Скриншот.png" in t.keyboard()[1] and "Не передавать" in t.labels(), str(t.labels()))
    t.press(t.labels()[0])
    text = t.keyboard()[1]
    check("в карточке новый текст и файл", "накричал" in text and "Файлы: «Скриншот.png»" in text, text[:400])
    t.press("Подтвердить")
    check("анкета заполнена", fill_profile(t))
    out = t.press("Данные верны")
    check("обращение зарегистрировано", out and "зарегистрировано" in out[-1], str(out))
    check("правка после регистрации без ответа бота", t.edit(first, "Директор нахамил мне при всех у кассы.", timeout=4) == [])


def scenario_uzbek(t: Tester):
    LINES.out.append("\n══ Сотрудник пишет по-узбекски")
    t.send("Direktor menga haqorat qildi")
    t.press("Я всё написал", quiet=2.5)
    t.press("Всё верно", quiet=2.5)
    check("вопросы и кнопки переведены", "[uz]" in t.keyboard()[1] and t.labels() == ["[uz] Мне неизвестно"], str(t.labels()))
    for _ in range(25):
        labels = t.labels()
        if "[uz] Подтвердить" in labels:
            break
        t.press(next(x for x in ("[uz] Мне неизвестно", "[uz] Материалов нет", "[uz] Дополнений нет") if x in labels))
    check("в карточке слова сотрудника дословно", "«Direktor menga haqorat qildi»" in t.keyboard()[1], t.keyboard()[1][:300])
    t.press("[uz] Подтвердить")
    t.send("+7 900 123-45-67")
    t.send("Казань, Лесная, 12")
    t.press("[uz] ММ")
    out = t.press("[uz] Данные верны")
    check("обращение зарегистрировано", out and out[-1].startswith("[uz]") and NUMBER.search(out[-1]), str(out))


def scenario_kinds(t: Tester):
    LINES.out.append("\n══ Вопрос по регламенту, запись без расшифровки, благодарность")
    t.send("Когда оплатят больничный?")
    out = t.press("Я всё написал", quiet=2.5)
    check("ответ по регламенту", t.labels() == ["Понятно", "Остался вопрос"], str(out))
    out = t.press("Понятно")
    check("вопрос закрыт без регистрации", out and not NUMBER.search(out[-1]), str(out))
    t.send("Привет")
    out = t.send("", files=[t.upload("Запись.ogg", b"OggS" + b"0" * 64)])
    check("запись без расшифровки: просьба написать текстом", len(out) == 1 and "текст" in out[0].lower(), str(out))
    t.send("Хочу поблагодарить кассира Лену за помощь.")
    t.press("Я всё написал", quiet=2.5)
    t.press("Всё верно", quiet=2.5)
    check("благодарность пройдена до карточки", answer_questions(t))
    out = t.press("Подтвердить")
    check("благодарность передана без анкеты и номера", out and "лагодарность" in out[-1] and not NUMBER.search(out[-1]), str(out))


def run(*steps) -> list[str]:
    """Сценарии одного сотрудника подряд; вывод собирается, чтобы строки не перемешались."""
    LINES.out = []
    for step, *args in steps:
        try:
            step(*args)
        except Exception as e:  # noqa: BLE001 — остальные сотрудники продолжают
            check(f"{step.__name__}: сбой", False, repr(e)[:300])
    print("\n".join(LINES.out), flush=True)


def main():
    ai = start([sys.executable, "-B", "tests/fake_ai.py", str(CFG["ai_port"])], "fake_ai.log")
    bot = start([sys.executable, "-B", "-m", "ombudsman.main_user"], "bot.log", f"http://localhost:{CFG['bot_port']}/health")
    try:
        t, t2, t3, t4 = (Tester(name) for name in ("tester", "tester2", "tester3", "tester4"))
        if sys.argv[1:] != ["restart"]:
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda steps: run(*steps), (
                    [(scenario_detailed, t), (scenario_recent, t), (scenario_emergency, t)],
                    [(scenario_edits_files, t2)], [(scenario_uzbek, t3)], [(scenario_kinds, t4)])))
        LINES.out = []
        bot = scenario_restart(t, bot)
        scenario_security(t)
        print("\n".join(LINES.out), flush=True)
    finally:
        stop(bot)
        stop(ai)
    errors = [ln for ln in open(os.path.join(DIR, "bot.log"), encoding="utf-8") if " ERROR " in ln or "Traceback" in ln]
    LINES.out = []
    check("в логе бота нет ошибок", not errors, "".join(errors[:5]))
    print("\n".join(LINES.out))
    print(f"\nИтого: {len(OK)} ✓, {len(FAIL)} ✗")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
