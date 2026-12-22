"""
Настройки окружения бота обращений (V3/05_Настройки.md, раздел 1).

Имена переменных — строчные, как в документации. Значения читаются один раз при импорте.
Настройки, которые меняются через админ-канал, хранятся в БД (см. settings.py).
"""

import logging
import os
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv(os.getenv("OMBUDSMAN_ENV_FILE") or None)

from . import logutil  # noqa: E402

LOG_NAME = "ombudsman"
logging.basicConfig(level=os.getenv("log_level", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(LOG_NAME)
logutil.install(os.getenv("log_tracebacks", "false").lower() == "true")


def _str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int(name: str, default: int) -> int:
    raw = _str(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = _str(name)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _bool(name: str, default: bool = False) -> bool:
    raw = _str(name).lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


def _int_list(name: str, default: str) -> list[int]:
    out = []
    for part in _str(name, default).split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


APP_ENV = _str("app_env", "development")
TEST_MODE = _bool("test_mode")
TEST_TIME_SCALE = max(1.0, _float("test_time_scale", 1)) if TEST_MODE else 1.0
DELIVERY_ENABLED = _bool("delivery_enabled")

MM_URL = _str("mm_url")
_parsed = urlparse(MM_URL if "://" in MM_URL else f"https://{MM_URL}") if MM_URL else None
MM_SCHEME = (_parsed.scheme if _parsed else "https") or "https"
MM_HOST = (_parsed.hostname if _parsed else "") or ""
MM_PORT = (_parsed.port if _parsed and _parsed.port else (443 if MM_SCHEME == "https" else 80))
MM_REQUEST_TIMEOUT_SEC = 30

CALL_CENTER_BOT_TOKEN = _str("call_center_bot_token")
CALL_CENTER_ADMIN_TOKEN = _str("call_center_admin_token")
SUPERADMIN_USERNAME = _str("superadmin_username").lstrip("@")

BOT_PUBLIC_URL = _str("bot_public_url").rstrip("/")
HTTP_PORT = _int("http_port", 8080)
BUTTON_SECRET = _str("button_secret")

DATABASE_URL = _str("database_url")
REDIS_URL = _str("redis_url")

FILE_MAX_MB = _int("file_max_mb", 20)
FILES_PER_PROBLEM = _int("files_per_problem", 5)
FILES_PER_APPEAL = _int("files_per_appeal", 20)
APPEAL_FILES_MAX_MB = _int("appeal_files_max_mb", 100)
SMTP_MESSAGE_MAX_MB = _int("smtp_message_max_mb", 10)
FILE_LINK_TTL_HOURS = _int("file_link_ttl_hours", 72)
DELIVERY_RETRY_DELAYS = _int_list("delivery_retry_delays_seconds", "30,120,600,1800,7200")

LLM_BASE_URL = _str("llm_base_url")
LLM_MODEL = _str("llm_model", "MagnitGPT")
LLM_API_KEY = _str("llm_api_key")
LLM_TIMEOUT_SECONDS = _int("llm_timeout_seconds", 30)
LLM_TEMPERATURE = _float("llm_temperature", 0)
LLM_MAX_TOKENS = _int("llm_max_tokens", 4000)
LLM_ENABLE_THINKING = _bool("llm_enable_thinking")
LLM_CONTEXT_TOKENS = _int("llm_context_tokens", 0)
LLM_CA_FILE = _str("llm_ca_file")

SCHEDULER_TICK_SEC = 1 if TEST_MODE else 5
