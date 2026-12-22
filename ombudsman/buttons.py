"""
Подпись контекста кнопок (образец — mattermost-bot-template/dispatch.py).

Кнопка несёт context: действие, сессию, версию состояния и значение. Любой, кто видит
кнопку, видит и контекст, поэтому в него кладётся подпись HMAC-SHA256 от канонического
JSON. Значения — строки: Mattermost гоняет context через Go map и возвращает строки
байт-в-байт.
"""

import hashlib
import hmac
import json

from .config import BUTTON_SECRET

_SIG = "_sig"
_UNSIGNED = {_SIG, "selected_option"}


def _canonical(context: dict) -> bytes:
    data = {k: v for k, v in context.items() if k not in _UNSIGNED}
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _signature(context: dict, secret: str) -> str:
    return hmac.new(secret.encode(), _canonical(context), hashlib.sha256).hexdigest()


def sign(context: dict, secret: str | None = None) -> dict:
    secret = BUTTON_SECRET if secret is None else secret
    ctx = {k: str(v) for k, v in context.items() if k != _SIG}
    ctx[_SIG] = _signature(ctx, secret)
    return ctx


def verify(context: dict, secret: str | None = None) -> bool:
    secret = BUTTON_SECRET if secret is None else secret
    sig = context.get(_SIG) if isinstance(context, dict) else None
    if not secret or not isinstance(sig, str):
        return False
    return hmac.compare_digest(sig, _signature(context, secret))
