"""
Обвязка тестов: поддельный Tag (FakeChat), свежая PostgreSQL на каждый тест, сценарный
помощник Dialog («написать», «нажать», «последние сообщения»).

База — TEST_DSN (по умолчанию контейнер tests/run_all.sh на порту 55470).
"""

import asyncio
import atexit
import hashlib
import itertools
import logging
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("button_secret", "test-secret-" + "x" * 32)
os.environ.setdefault("bot_public_url", "http://bot.test")

import asyncpg  # noqa: E402

from ombudsman import catalog, db, settings, texts  # noqa: E402
from ombudsman.chat import Chat  # noqa: E402
from ombudsman.config import log  # noqa: E402
from ombudsman.interview.engine import Interview  # noqa: E402
from tests.fake_ai import FakeGateway  # noqa: E402

logging.getLogger().setLevel(logging.ERROR)
log.setLevel(logging.ERROR)
texts.load()
TEST_DSN = os.getenv("TEST_DSN", "postgresql://postgres:test@127.0.0.1:55470/postgres")
CATALOG = ROOT / "tests" / "data" / "test_catalog.xlsx"


class FakeChat(Chat):
    def __init__(self):
        self.bot_id = "bot"
        self.posts: dict[str, dict] = {}
        self.order: list[str] = []
        self.counter = itertools.count(1)
        self.profiles: dict[str, dict] = {}
        self.files: dict[str, dict] = {}
        self.transcripts: dict[str, str] = {}
        self.heads: dict[str, bytes | None] = {}  # первые байты файла; по умолчанию — картинка
        self.missed: list[dict] = []  # посты, пришедшие без связи: их отдаёт posts_since
        self.fail_send = False

    async def send(self, channel_id, text, keys=None, root_id=""):
        if self.fail_send:
            raise RuntimeError("Tag недоступен (тест)")
        pid = f"p{next(self.counter)}"
        self.posts[pid] = {"channel": channel_id, "text": text, "keys": list(keys or [])}
        self.order.append(pid)
        return pid

    async def edit(self, post_id, text, keys=None):
        if post_id in self.posts:
            self.posts[post_id].update({"text": text, "keys": list(keys or [])})
        return True

    async def direct_channel(self, user_id):
        return f"dm-{user_id}"

    async def user(self, user_id):
        return self.profiles.get(user_id, {"username": user_id, "first_name": "Андрей", "last_name": "Соколов",
                                           "position": "продавец-кассир"})

    async def file_info(self, file_id):
        return self.files.get(file_id)

    async def transcribe(self, file_id):
        return self.transcripts.get(file_id)

    async def file_head(self, file_id):
        return self.heads.get(file_id, b"\x89PNG\r\n")

    async def posts_since(self, channel_id, since_ms):
        return [p for p in self.missed if p["channel_id"] == channel_id]


def _digest() -> str:
    """Отпечаток всего, из чего собирается база: миграции, тексты, каталог, разбор каталога."""
    h = hashlib.sha256()
    for path in [*sorted((ROOT / "ombudsman" / "migrations").glob("*.sql")), texts.DEFAULT_SOURCE, CATALOG,
                 ROOT / "ombudsman" / "catalog.py", ROOT / "ombudsman" / "db.py"]:
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


def _dsn(name: str) -> str:
    return TEST_DSN.rsplit("/", 1)[0] + "/" + name


_own: set[str] = set()


def _drop_own(name: str):
    """База процесса удаляется вместе с ним: в общем PostgreSQL остаётся только шаблон."""
    async def drop():
        admin = await asyncpg.connect(TEST_DSN)
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.close()
    try:
        asyncio.run(drop())
    except Exception:  # noqa: BLE001 — контейнер уже остановлен
        pass


async def reset_db():
    """Чистая база теста — копия шаблона. У каждого процесса она своя: наборы идут параллельно."""
    await db.close()
    template, name = f"tpl_{_digest()}", f"t_{os.getpid()}"
    admin = await asyncpg.connect(TEST_DSN)
    try:
        await admin.execute("SELECT pg_advisory_lock(15)")
        if not await admin.fetchval("SELECT count(*) FROM pg_database WHERE datname = $1", template):
            await admin.execute(f"DROP DATABASE IF EXISTS {template}_new WITH (FORCE)")
            await admin.execute(f"CREATE DATABASE {template}_new")
            await db.connect(_dsn(f"{template}_new"))
            async with db.pool().acquire() as conn:
                await texts.store(conn)
            await settings.load()
            async with db.pool().acquire() as conn:
                await catalog.apply(conn, catalog.parse(CATALOG.read_bytes()), "test_catalog.xlsx")
            await db.close()
            await admin.execute(f"ALTER DATABASE {template}_new RENAME TO {template}")
        await admin.execute("SELECT pg_advisory_unlock(15)")
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
    finally:
        await admin.close()
    await db.connect(_dsn(name))
    if name not in _own:
        _own.add(name)
        atexit.register(_drop_own, name)
    settings._cache.clear()
    settings._cache.update(settings.DEFAULTS)
    await settings.load()


class Dialog:
    """Один сотрудник в ЛС с ботом."""

    def __init__(self, engine: Interview, chat: FakeChat, user: str = "u1"):
        self.engine, self.chat, self.user = engine, chat, user
        self.channel = f"dm-{user}"
        self.seen = 0
        self.post_seq = itertools.count(1)
        self.last_post = ""

    async def send(self, text: str = "", files: list | None = None):
        self.last_post = f"in-{self.user}-{next(self.post_seq)}"
        await self.engine.on_message(self.user, self.channel, self.last_post, text, files or [], username=self.user)
        return self.new()

    async def edit(self, post_id: str, text: str):
        await self.engine.on_post_edited(self.user, self.channel, post_id, text)
        return self.new()

    async def delete(self, post_id: str):
        await self.engine.on_post_deleted(self.user, self.channel, post_id)
        return self.new()

    def keyboard(self) -> tuple[str, list]:
        for pid in reversed(self.chat.order):
            post = self.chat.posts[pid]
            if post["channel"] == self.channel and post["keys"]:
                return pid, post["keys"]
        raise AssertionError("нет активной клавиатуры")

    def labels(self) -> list[str]:
        try:
            return [k["label"] for k in self.keyboard()[1]]
        except AssertionError:
            return []

    async def press(self, label: str):
        pid, keys = self.keyboard()
        key = next((k for k in keys if k["label"] == label), None)
        assert key is not None, f"кнопки «{label}» нет: {[k['label'] for k in keys]}"
        context = {k: v for k, v in key.items() if k not in ("label", "style")}
        await self.engine.on_button(self.user, self.channel, pid, context)
        return self.new()

    async def press_stale(self, pid: str, key: dict):
        context = {k: v for k, v in key.items() if k not in ("label", "style")}
        await self.engine.on_button(self.user, self.channel, pid, context)
        return self.new()

    def new(self) -> list[str]:
        mine = [p for p in self.chat.order if self.chat.posts[p]["channel"] == self.channel]
        out = [self.chat.posts[p]["text"] for p in mine[self.seen:]]
        self.seen = len(mine)
        return out

    def all_text(self) -> str:
        return "\n---\n".join(self.chat.posts[p]["text"] for p in self.chat.order if self.chat.posts[p]["channel"] == self.channel)

    def keyboards_visible(self) -> int:
        return sum(1 for p in self.chat.order if self.chat.posts[p]["channel"] == self.channel and self.chat.posts[p]["keys"])


class BotTestCase(unittest.IsolatedAsyncioTestCase):
    gateway_kwargs: dict = {}

    async def asyncSetUp(self):
        await reset_db()
        self.chat = FakeChat()
        self.gateway = FakeGateway(**self.gateway_kwargs)
        self.engine = Interview(self.chat, self.gateway)
        self.d = Dialog(self.engine, self.chat)

    async def asyncTearDown(self):
        await db.close()

    async def fetch(self, sql, *args):
        return [dict(r) for r in await db.pool().fetch(sql, *args)]

    async def fetchval(self, sql, *args):
        return await db.pool().fetchval(sql, *args)


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)
