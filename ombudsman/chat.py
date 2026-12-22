"""
Слой общения с Tag. Сценарий работает с интерфейсом Chat, а не с драйвером напрямую:
в тестах его заменяет FakeChat, на стенде и в работе — MMChat.

Кнопка описывается словарём {"label", "action", "value"}; контекст (сессия и версия
состояния) добавляет сценарий, подпись — MMChat.
"""

import asyncio
import os
import time

from . import buttons, logutil
from .config import (BOT_PUBLIC_URL, CALL_CENTER_BOT_TOKEN, MM_HOST, MM_PORT,
                     MM_REQUEST_TIMEOUT_SEC, MM_SCHEME, log)



class Chat:
    """Интерфейс. Все методы асинхронные и не бросают исключений наружу, кроме send."""

    bot_id: str = ""

    async def send(self, channel_id: str, text: str, keys: list | None = None, root_id: str = "") -> str:
        raise NotImplementedError

    async def edit(self, post_id: str, text: str, keys: list | None = None) -> bool:
        raise NotImplementedError

    async def direct_channel(self, user_id: str) -> str:
        raise NotImplementedError

    async def user(self, user_id: str) -> dict:
        raise NotImplementedError

    async def file_info(self, file_id: str) -> dict | None:
        raise NotImplementedError

    async def transcribe(self, file_id: str) -> str | None:
        """Текст голосового. None — расшифровка недоступна или пуста."""
        raise NotImplementedError

    async def file_head(self, file_id: str) -> bytes | None:
        """Первые байты файла для проверки типа. None — файл не читается."""
        raise NotImplementedError

    async def posts_since(self, channel_id: str, since_ms: int) -> list[dict]:
        """Посты канала после момента since_ms по порядку: догнать пропущенное после обрыва связи."""
        return []

    async def typing(self, channel_id: str):
        return None


def build_actions(keys: list | None) -> list:
    actions = []
    for key in keys or []:
        ctx = buttons.sign({k: v for k, v in key.items() if k not in ("label", "style")})
        action = {
            "id": "b" + ctx["_sig"][:16],
            "type": "button",
            "name": key["label"],
            "integration": {"url": f"{BOT_PUBLIC_URL}/button", "context": ctx},
        }
        if key.get("style"):
            action["style"] = key["style"]
        actions.append(action)
    return actions


def post_props(keys: list | None) -> dict:
    actions = build_actions(keys)
    return {"attachments": [{"actions": actions}] if actions else []}


class MMChat(Chat):
    """Реальный Tag через mattermostdriver (синхронный — вызовы уходят в потоки)."""

    def __init__(self, token: str = CALL_CENTER_BOT_TOKEN):
        os.environ["OMBUDSMAN_MM_SCHEME"] = MM_SCHEME
        from . import ssl_patch
        ssl_patch.sslapply()
        import urllib3
        urllib3.disable_warnings()
        from mattermostdriver import Driver
        logutil.silence_mattermostdriver()
        self.driver = Driver({
            "url": MM_HOST, "token": token, "scheme": MM_SCHEME, "port": MM_PORT,
            "verify": False, "request_timeout": MM_REQUEST_TIMEOUT_SEC,
        })
        self._dm_cache: dict[str, str] = {}

    async def _call(self, func, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: func(*args, **kwargs))

    async def login(self) -> dict:
        await self._call(self.driver.login)
        me = await self._call(self.driver.users.get_user, "me")
        self.bot_id = me["id"]
        return me

    async def send(self, channel_id, text, keys=None, root_id=""):
        options = {"channel_id": channel_id, "message": text, "props": post_props(keys)}
        if root_id:
            options["root_id"] = root_id
        started = int(time.time() * 1000)
        try:
            post = await self._call(self.driver.posts.create_post, options=options)
            return post["id"]
        except Exception as e:
            found = await self._created_despite_error(channel_id, text, started)
            if found:
                return found
            log.warning("Не удалось отправить сообщение в %s: %s", channel_id, logutil.brief(e))
            raise

    async def _created_despite_error(self, channel_id, text, started_ms) -> str | None:
        await asyncio.sleep(1.5)
        try:
            resp = await self._call(self.driver.posts.get_posts_for_channel, channel_id,
                                    params={"since": started_ms - 5000})
        except Exception:  # noqa: BLE001
            return None
        for post_id, post in ((resp or {}).get("posts") or {}).items():
            if post.get("user_id") == self.bot_id and post.get("message") == text and not post.get("delete_at"):
                return post_id
        return None

    async def edit(self, post_id, text, keys=None):
        if not post_id:
            return False
        try:
            await self._call(self.driver.posts.patch_post, post_id,
                             options={"message": text, "props": post_props(keys)})
            return True
        except Exception as e:  # noqa: BLE001
            logutil.warn_throttled(log, f"edit:{post_id}", "Не удалось изменить пост %s: %s", post_id, logutil.brief(e))
            return False

    async def direct_channel(self, user_id):
        if user_id in self._dm_cache:
            return self._dm_cache[user_id]
        ch = await self._call(self.driver.channels.create_direct_message_channel, [self.bot_id, user_id])
        self._dm_cache[user_id] = ch["id"]
        return ch["id"]

    async def user(self, user_id):
        try:
            return await self._call(self.driver.users.get_user, user_id)
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось получить профиль %s: %s", user_id, logutil.brief(e))
            return {}

    async def file_info(self, file_id):
        try:
            return await self._call(self.driver.files.get_file_metadata, file_id)
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось получить файл %s: %s", file_id, logutil.brief(e))
            return None

    async def transcribe(self, file_id):
        try:
            resp = await self._call(self.driver.client.post, f"/files/{file_id}/transcription")
        except Exception as e:  # noqa: BLE001 — выключено на сервере (501), нет доступа, нет расшифровки
            log.info("Расшифровка файла %s недоступна: %s", file_id, logutil.brief(e))
            return None
        text = (resp or {}).get("text") if isinstance(resp, dict) else None
        return text.strip() if isinstance(text, str) and text.strip() else None

    async def file_head(self, file_id):
        import requests
        client = self.driver.client

        def read():
            with requests.get(f"{client.url}/files/{file_id}", headers=client.auth_header(), verify=False, stream=True,
                              timeout=MM_REQUEST_TIMEOUT_SEC) as resp:
                resp.raise_for_status()
                return next(resp.iter_content(64), b"")
        try:
            return await self._call(read)
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось проверить файл %s: %s", file_id, logutil.brief(e))
            return None

    async def posts_since(self, channel_id, since_ms):
        try:
            resp = await self._call(self.driver.posts.get_posts_for_channel, channel_id, params={"since": since_ms})
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось прочитать канал %s: %s", channel_id, logutil.brief(e))
            return []
        return sorted(((resp or {}).get("posts") or {}).values(), key=lambda p: p.get("create_at") or 0)

    async def typing(self, channel_id):
        try:
            await self._call(self.driver.client.post, f"/users/{self.bot_id}/typing", options={"channel_id": channel_id})
        except Exception:  # noqa: BLE001 — индикатор не важен
            pass
