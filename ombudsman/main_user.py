"""
Точка входа call_center_bot — приём обращений в ЛС (этап 1).

Порядок старта: проверка настроек → вход в Tag → БД (миграции, тексты, настройки) →
HTTP-сервер (/health, /button) → websocket и планировщик таймеров.
Обработка сообщения идёт отдельной задачей: драйвер вызывает обработчик событий внутри
wait_for с таймаутом и отменяет всё, что не успело.

  python -m ombudsman.main_user
"""

import asyncio
import json
import signal
import sys
from concurrent.futures import ThreadPoolExecutor

from aiohttp import web

from . import buttons, db, health, logutil, settings, texts
from .ai.client import Gateway
from .chat import MMChat
from .config import (APP_ENV, BOT_PUBLIC_URL, BUTTON_SECRET, CALL_CENTER_BOT_TOKEN, DATABASE_URL, HTTP_PORT, LLM_BASE_URL,
                     MM_HOST, SCHEDULER_TICK_SEC, TEST_MODE, log)
from .interview import store
from .interview.engine import Interview

_tasks: set[asyncio.Task] = set()


def preflight() -> int:
    """Число критичных ошибок настройки. При ошибках бот не стартует."""
    problems = []
    if not MM_HOST:
        problems.append("mm_url не задан")
    if not CALL_CENTER_BOT_TOKEN:
        problems.append("call_center_bot_token не задан")
    if not DATABASE_URL:
        problems.append("database_url не задан")
    if not BOT_PUBLIC_URL.startswith(("http://", "https://")):
        problems.append("bot_public_url должен начинаться с http:// или https://")
    if len(BUTTON_SECRET) < 32:
        problems.append("button_secret короче 32 символов")
    if TEST_MODE and APP_ENV == "production":
        problems.append("test_mode=true запрещён при app_env=production")
    if not LLM_BASE_URL:
        log.warning("⚠ llm_base_url не задан: разбор ИИ недоступен, бот пойдёт резервным путём")
    for p in problems:
        log.critical("✗ %s", p)
    if TEST_MODE:
        log.warning("⚠ Тестовый режим: в сообщения бота добавляются служебные записи")
    return len(problems)


def _spawn(coro):
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


class Bot:
    def __init__(self):
        self.chat = MMChat()
        self.engine = Interview(self.chat, Gateway())
        self._timers: set = set()  # таймеры в работе: следующий проход планировщика их не повторяет

    async def on_ws_event(self, raw):
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            event, meta = data.get("event"), data.get("data") or {}
            if event not in ("posted", "post_edited", "post_deleted"):
                return
            post = json.loads(meta.get("post") or "{}")
            if post.get("user_id") == self.chat.bot_id or post.get("type"):
                return
            if event != "posted":
                _spawn(self.changed(event, post))  # тип канала в событии не приходит: пост ищем в БД
                return
            if meta.get("channel_type") != "D" or not ((post.get("message") or "").strip() or post.get("file_ids")):
                return
            _spawn(self.handle(post, (meta.get("sender_name") or "").lstrip("@")))
        except Exception as e:  # noqa: BLE001
            log.error("Ошибка разбора события websocket: %s", logutil.brief(e))

    async def changed(self, event: str, post: dict):
        try:
            if event == "post_deleted":
                await self.engine.on_post_deleted(post["user_id"], post["channel_id"], post["id"])
            else:
                await self.engine.on_post_edited(post["user_id"], post["channel_id"], post["id"], post.get("message") or "")
        except Exception as e:  # noqa: BLE001
            log.error("Ошибка обработки правки %s: %s", post.get("id"), logutil.brief(e), exc_info=logutil.tracebacks_enabled())

    async def handle(self, post: dict, username: str):
        user = await self.chat.user(post["user_id"])
        if user.get("is_bot"):
            return  # бота отличаем по профилю, а не по props: их может подделать любой пользователь
        try:
            log.info("[%s] сообщение (%d симв.)%s", username, len(post.get("message") or ""),
                     " [+файл]" if post.get("file_ids") else "")
            await self.engine.on_message(post["user_id"], post["channel_id"], post["id"], post.get("message") or "",
                                         post.get("file_ids") or [], username=username)
        except Exception as e:  # noqa: BLE001
            await self._failed(post["channel_id"], f"сообщения {post.get('id')}", e)

    async def _failed(self, channel_id: str, what: str, error: Exception):
        """Сотрудник видит только общий текст, причина остаётся в логе (T84)."""
        log.error("Ошибка обработки %s: %s", what, logutil.brief(error), exc_info=logutil.tracebacks_enabled())
        try:
            await self.chat.send(channel_id, texts.t("TECH_ERROR"))
        except Exception:  # noqa: BLE001
            pass

    async def button(self, request: web.Request):
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return web.json_response({}, status=400)
        context = payload.get("context") or {}
        if not buttons.verify(context):
            logutil.warn_throttled(log, "button:sig", "Отклонено нажатие с неверной подписью")
            return web.json_response({"ephemeral_text": "Запрос не прошёл проверку подлинности."})
        try:
            resp = await self.engine.on_button(payload.get("user_id", ""), payload.get("channel_id", ""),
                                               payload.get("post_id", ""), context)
        except Exception as e:  # noqa: BLE001
            await self._failed(payload.get("channel_id", ""), "кнопки", e)
            resp = {}
        return web.json_response(resp or {})

    async def health(self, _request):
        ok, info = health.snapshot(SCHEDULER_TICK_SEC)
        return web.json_response(info, status=200 if ok else 503)

    async def timer(self, timer: dict):
        try:
            await self.engine.on_timer(timer)
        except Exception as e:  # noqa: BLE001 — срок перенесён, планировщик повторит
            log.error("Ошибка таймера %s: %s", timer["kind"], logutil.brief(e), exc_info=logutil.tracebacks_enabled())
        finally:
            self._timers.discard(timer["id"])

    async def watch_connection(self):
        """После старта и каждого восстановления websocket дочитать то, что пришло без связи."""
        was = False
        while True:
            now = health.ws_connected()
            if now and not was:
                _spawn(self.engine.recover())
            was = now
            await asyncio.sleep(1)

    async def scheduler(self):
        while True:
            health.mark_tick()
            try:
                for timer in await store.due_timers():
                    if timer["id"] not in self._timers:
                        self._timers.add(timer["id"])
                        _spawn(self.timer(timer))
            except Exception as e:  # noqa: BLE001
                logutil.warn_throttled(log, "scheduler", "Планировщик: %s", logutil.brief(e))
            await asyncio.sleep(SCHEDULER_TICK_SEC)

    async def run(self):
        app = web.Application()
        app.router.add_get("/health", self.health)
        app.router.add_post("/button", self.button)
        runner = web.AppRunner(app, shutdown_timeout=8)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", HTTP_PORT).start()
        log.info("HTTP-сервер на порту %s", HTTP_PORT)
        from mattermostdriver.websocket import Websocket
        self.chat.driver.websocket = Websocket(self.chat.driver.options, self.chat.driver.client.token)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        ws = asyncio.create_task(self.chat.driver.websocket.connect(self.on_ws_event))
        sched = asyncio.create_task(self.scheduler())
        watch = asyncio.create_task(self.watch_connection())
        log.info("Бот обращений запущен.")
        await stop.wait()
        for task in (ws, sched, watch):
            task.cancel()
        if _tasks:
            await asyncio.wait(_tasks, timeout=5)
        await runner.cleanup()
        log.info("Бот обращений остановлен.")


async def main() -> int:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=32, thread_name_prefix="mm"))
    loop.set_exception_handler(logutil.asyncio_exception_handler(log))
    if preflight():
        log.critical("Запуск прерван: исправьте отмеченные (✗) настройки.")
        return 1
    bot = Bot()
    try:
        me = await bot.chat.login()
        log.info("Подключение к Tag как @%s", me.get("username"))
    except Exception as e:  # noqa: BLE001
        log.critical("Не удалось войти в Tag: %s", logutil.brief(e))
        return 1
    try:
        await db.connect(lock_key=15_000_101)
        texts.load()
        async with db.pool().acquire() as conn:
            await texts.store(conn)
        await settings.load()
    except Exception as e:  # noqa: BLE001
        log.critical("БД: %s", logutil.brief(e))
        await db.close()
        return 1
    try:
        await bot.run()
    finally:
        await db.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)
