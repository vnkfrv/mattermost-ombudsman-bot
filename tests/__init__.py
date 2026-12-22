"""Окружение тестов задаётся до первого импорта ombudsman.config."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("button_secret", "test-secret-" + "x" * 32)
os.environ.setdefault("bot_public_url", "http://bot.test")
