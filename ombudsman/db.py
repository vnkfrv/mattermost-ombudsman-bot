"""
PostgreSQL (asyncpg): пул, нумерованные миграции и блокировка «один экземпляр процесса».

Миграции лежат в migrations/NNN_*.sql и применяются по порядку, каждая один раз и
целиком в своей транзакции. Номер применённой записывается в schema_migrations.
"""

import asyncio
import json
from pathlib import Path

import asyncpg

from .config import DATABASE_URL, log

MIGRATIONS = Path(__file__).with_name("migrations")
_pool: asyncpg.Pool | None = None
_lock_conn: asyncpg.Connection | None = None


async def _init_conn(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    await conn.set_type_codec("json", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect(dsn: str = "", lock_key: int | None = None) -> asyncpg.Pool:
    global _pool, _lock_conn
    dsn = dsn or DATABASE_URL
    last = None
    for attempt in range(1, 11):
        try:
            _pool = await asyncpg.create_pool(dsn=dsn, min_size=1, max_size=10, init=_init_conn)
            break
        except (OSError, asyncpg.PostgresError) as e:
            last = e
            log.warning("БД недоступна (попытка %d/10): %s", attempt, e)
            await asyncio.sleep(2)
    if _pool is None:
        raise RuntimeError(f"Не удалось подключиться к PostgreSQL: {last}")
    if lock_key is not None:
        _lock_conn = await asyncpg.connect(dsn)
        if not await _lock_conn.fetchval("SELECT pg_try_advisory_lock($1)", lock_key):
            await close()
            raise RuntimeError("на этой базе уже работает такой же процесс бота — остановите его")
    await migrate()
    return _pool


async def migrate():
    async with pool().acquire() as conn:
        await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                           "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        # Две копии процесса не должны применять одну миграцию одновременно.
        await conn.execute("SELECT pg_advisory_lock(15000001)")
        try:
            done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
            for path in sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql")):
                version = int(path.name[:3])
                if version in done:
                    continue
                async with conn.transaction():
                    await conn.execute(path.read_text(encoding="utf-8"))
                    await conn.execute("INSERT INTO schema_migrations(version, name) VALUES ($1, $2)",
                                       version, path.name)
                log.info("БД: применена миграция %s", path.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(15000001)")


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("БД не подключена")
    return _pool


async def close():
    global _pool, _lock_conn
    if _lock_conn is not None:
        await _lock_conn.close()
        _lock_conn = None
    if _pool is not None:
        await _pool.close()
        _pool = None
