"""
Клиент корпоративного шлюза MagnitGPT и чат обращения.

Шлюз — OpenAI-совместимый POST {llm_base_url}/v1/chat/completions с Bearer-токеном, как в
ботах 03 и 07. Диалог шлюз не хранит, поэтому цепочку строит бот: все сообщения чата
обращения лежат в ai_messages, и каждый вызов отправляет их целиком, добавляя новое
(V3/07, раздел «Корпоративный ИИ-шлюз»).
"""

import asyncio
import json
import time

import requests

from .. import db, logutil, settings
from ..config import (LLM_API_KEY, LLM_BASE_URL, LLM_CA_FILE, LLM_CONTEXT_TOKENS, LLM_ENABLE_THINKING,
                      LLM_MAX_TOKENS, LLM_MODEL, LLM_TEMPERATURE, LLM_TIMEOUT_SECONDS, log)
from . import validate

_RETRIES = 2


class AIError(RuntimeError):
    pass


def chat_url(base: str) -> str:
    url = (base or "").strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


class Gateway:
    """HTTP-шлюз. Синхронный requests уходит в поток."""

    def __init__(self, base_url: str = LLM_BASE_URL, api_key: str = LLM_API_KEY, model: str = LLM_MODEL):
        self.url = chat_url(base_url) if base_url else ""
        self.api_key = api_key
        self.model = model or "MagnitGPT"

    def _post(self, messages: list[dict]) -> str:
        if not self.url:
            raise AIError("шлюз ИИ не настроен (llm_base_url)")
        payload = {"model": self.model, "messages": messages, "temperature": LLM_TEMPERATURE,
                   "max_tokens": LLM_MAX_TOKENS, "chat_template_kwargs": {"enable_thinking": LLM_ENABLE_THINKING}}
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        last = None
        for attempt in range(1, _RETRIES + 2):
            try:
                resp = requests.post(self.url, json=payload, headers=headers, timeout=LLM_TIMEOUT_SECONDS,
                                     verify=LLM_CA_FILE or True)
            except (requests.Timeout, requests.ConnectionError) as e:
                last = e
                time.sleep(1.5 * attempt)
                continue
            if 500 <= resp.status_code < 600 and attempt <= _RETRIES:
                last = AIError(f"шлюз ответил {resp.status_code}")
                time.sleep(1.5 * attempt)
                continue
            if resp.status_code != 200:
                raise AIError(f"шлюз ответил {resp.status_code}: {resp.text[:200]}")
            try:
                data = resp.json()
                return data["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as e:
                raise AIError(f"неожиданный ответ шлюза: {resp.text[:200]}") from e
        raise AIError(f"шлюз недоступен: {last}")

    async def complete(self, messages: list[dict]) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._post, messages)


class Conversation:
    """Чат одного обращения. ask() добавляет запрос, вызывает модель, проверяет JSON и
    сохраняет ответ. При неверном ответе — один повтор с причиной, затем None."""

    def __init__(self, gateway, session_id: str):
        self.gateway = gateway
        self.session_id = session_id
        self.conv_id = None

    async def _ensure(self, system_prompt: str, catalog_prompt: str):
        async with db.pool().acquire() as conn, conn.transaction():
            row = await conn.fetchrow("SELECT id FROM ai_conversations WHERE session_id = $1", self.session_id)
            if row:
                self.conv_id = row["id"]
                return
            self.conv_id = await conn.fetchval(
                "INSERT INTO ai_conversations(session_id, model) VALUES ($1, $2) RETURNING id",
                self.session_id, getattr(self.gateway, "model", LLM_MODEL))
            await conn.execute("INSERT INTO ai_messages(conversation_id, position, role, content) VALUES "
                               "($1, 1, 'system', $2), ($1, 2, 'user', $3), ($1, 3, 'assistant', $4)",
                               self.conv_id, system_prompt, catalog_prompt, '{"ok": true}')

    async def _messages(self, conn) -> list[dict]:
        rows = await conn.fetch("SELECT position, role, content FROM ai_messages WHERE conversation_id = $1 "
                                "ORDER BY position", self.conv_id)
        return [{"role": r["role"], "content": r["content"], "position": r["position"]} for r in rows]

    async def _append(self, conn, role: str, content: str):
        await conn.execute("INSERT INTO ai_messages(conversation_id, position, role, content) "
                           "SELECT $1, COALESCE(MAX(position), 0) + 1, $2, $3 FROM ai_messages WHERE conversation_id = $1",
                           self.conv_id, role, content)

    async def calls_made(self) -> int:
        return await db.pool().fetchval("SELECT count(*) FROM ai_runs r JOIN ai_conversations c ON c.id = r.conversation_id "
                                        "WHERE c.session_id = $1", self.session_id) or 0

    @staticmethod
    def compact(messages: list[dict], state_summary: str) -> list[dict]:
        """Сокращение истории под предел контекста: ранние ответы модели заменяются итогом,
        уже сохранённым в БД, без нового вызова (V3/07, «Корпоративный ИИ-шлюз»). Порядок и
        чередование ролей не меняются, в БД история остаётся полной."""
        if not LLM_CONTEXT_TOKENS:
            return messages
        budget = LLM_CONTEXT_TOKENS * 3  # грубо: ~3 символа на токен для русского текста
        if sum(len(m["content"]) for m in messages) <= budget:
            return messages
        early = [i for i, m in enumerate(messages) if m["role"] == "assistant" and i > 2][:-1]
        out = [dict(m) for m in messages]
        for i in early:
            out[i]["content"] = '{"compacted": true}'
        if early:
            out[early[-1]]["content"] = json.dumps({"compacted": True, "state": state_summary}, ensure_ascii=False)
        return out

    async def ask(self, stage: str, prompt: str, check, system_prompt: str, catalog_prompt: str,
                  state_summary: str = "") -> dict | None:
        """check(ответ, final) → (результат, ошибка); final — второй, последний ответ модели.
        Соединение с БД на время ответа модели не удерживается."""
        limit = int(settings.get("max_ai_calls_per_appeal") or 0)
        conn = db.pool()
        await self._ensure(system_prompt, catalog_prompt)
        if limit and await self.calls_made() >= limit:
            log.warning("Сессия %s: достигнут предел вызовов ИИ (%d)", self.session_id, limit)
            return None
        messages = await self._messages(conn)
        if messages[-1]["role"] == "user":  # прошлый запрос прервал перезапуск бота: роли должны чередоваться
            await self._append(conn, "assistant", '{"skipped": true}')
        await self._append(conn, "user", prompt)
        error = ""
        for attempt in (1, 2):
            messages = self.compact([{"role": m["role"], "content": m["content"]}
                                     for m in await self._messages(conn)], state_summary)
            try:
                content = await self.gateway.complete(messages)
            except Exception as e:  # noqa: BLE001 — сеть, шлюз, таймаут
                error = logutil.brief(e)
                # Запрос без ответа нарушил бы чередование ролей в следующих вызовах.
                await self._append(conn, "assistant", '{"skipped": true}')
                await conn.execute("INSERT INTO ai_runs(conversation_id, stage, outcome, error) VALUES ($1,$2,'error',$3)",
                                   self.conv_id, stage, error)
                log.warning("ИИ, этап %s: %s", stage, error)
                return None
            await self._append(conn, "assistant", content)
            result, error = check(content, attempt == 2)
            if result is not None:
                await conn.execute("INSERT INTO ai_runs(conversation_id, stage, outcome, result) VALUES ($1,$2,'ok',$3)",
                                   self.conv_id, stage, result)
                return result
            await conn.execute("INSERT INTO ai_runs(conversation_id, stage, outcome, error) VALUES ($1,$2,'invalid',$3)",
                               self.conv_id, stage, error)
            if attempt == 1:
                await self._append(conn, "user", "Ответ не принят: " + error +
                                   ". Повтори ответ на последний этап строго JSON по схеме.")
        log.warning("ИИ, этап %s: ответ не прошёл проверку дважды: %s", stage, error)
        return None

    async def message_count(self) -> int:
        return await db.pool().fetchval("SELECT count(*) FROM ai_messages m JOIN ai_conversations c ON c.id = m.conversation_id "
                                        "WHERE c.session_id = $1", self.session_id) or 0


def dumps(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


__all__ = ["AIError", "Gateway", "Conversation", "chat_url", "dumps", "validate"]
