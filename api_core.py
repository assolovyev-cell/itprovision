"""Базовые примитивы HTTP API 0.6.4 без внешних зависимостей.

Модуль намеренно не зависит ни от FastAPI, ни от psycopg: аутентификация,
роли, пагинация, маскирование секретов и ограничение частоты проверяются
обычными unit-тестами в любой среде.

Связанные требования: A-02 (аутентификация и роли), A-03 (секреты не
возвращаются), A-13 (единый формат ошибок), A-15 (пагинация).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

ROLE_ADMIN = "admin"
ROLE_OPERATOR = "operator"
ROLES = (ROLE_ADMIN, ROLE_OPERATOR)

PBKDF2_ITERATIONS = 240_000
TOKEN_TTL_SECONDS = 8 * 3600
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
MIN_PASSWORD_LENGTH = 8


class ApiError(Exception):
    """Ошибка API с машиночитаемым кодом, HTTP-статусом и деталями."""

    def __init__(self, code: str, message: str, *, status: int = 400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details

    def to_dict(self) -> dict:
        body: dict = {"error": {"code": self.code, "message": self.message}}
        if self.details is not None:
            body["error"]["details"] = self.details
        return body


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


# --- пароли -------------------------------------------------------------

def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS,
                  salt: bytes | None = None) -> str:
    """Хеш пароля в формате pbkdf2_sha256<dollar><iterations><dollar><salt><dollar><hash>.

    Открытый пароль не сохраняется ни в базе, ни в логах.
    """
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise ApiError("weak_password",
                       f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов",
                       status=422)
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    """Сверка пароля с хешем. Несовпадение и повреждённый хеш — False."""
    try:
        algorithm, iterations, salt_b64, digest_b64 = str(encoded or "").split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     _b64d(salt_b64), int(iterations))
        expected = _b64d(digest_b64)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# --- токены -------------------------------------------------------------

def issue_token(subject: str, role: str, *, secret: str,
                ttl_seconds: int = TOKEN_TTL_SECONDS,
                now: float | None = None) -> str:
    """Подписанный HMAC-токен формата payload.signature.

    Состояние на сервере не хранится: отзыв пользователя проверяется по
    таблице api_users при каждом запросе.
    """
    if not isinstance(secret, str) or not secret.strip():
        raise ApiError("missing_token_secret", "Не задан API_TOKEN_SECRET", status=500)
    issued = int(now if now is not None else time.time())
    payload = {
        "sub": subject,
        "role": role,
        "iat": issued,
        "exp": issued + int(ttl_seconds),
        "jti": secrets.token_hex(8),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    return f"{_b64e(raw)}.{_b64e(signature)}"


def decode_token(token: str, *, secret: str, now: float | None = None) -> dict:
    """Проверить подпись и срок токена. Ошибки — ApiError со статусом 401."""
    if not isinstance(secret, str) or not secret.strip() or not isinstance(token, str) or len(token)>4096 or token.count(".") != 1:
        raise ApiError("invalid_token", "Токен не задан или повреждён", status=401)
    payload_b64, signature_b64 = token.split(".", 1)
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", payload_b64) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", signature_b64):
            raise ValueError("noncanonical token")
        raw = _b64d(payload_b64)
        signature = _b64d(signature_b64)
        if _b64e(raw) != payload_b64 or _b64e(signature) != signature_b64:
            raise ValueError("noncanonical token")
    except Exception:
        raise ApiError("invalid_token", "Токен не задан или повреждён", status=401)
    expected = hmac.new((secret or "").encode("utf-8"), raw, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected):
        raise ApiError("invalid_token", "Подпись токена не совпадает", status=401)
    def unique_claims(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate claim")
            result[key] = value
        return result
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_claims)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ApiError("invalid_token", "Токен не задан или повреждён", status=401)
    if (not isinstance(payload, dict) or not isinstance(payload.get("sub"), str)
            or not 1 <= len(payload["sub"]) <= 64 or payload.get("role") not in ROLES
            or type(payload.get("iat")) is not int or type(payload.get("exp")) is not int
            or not isinstance(payload.get("jti"), str) or not 1 <= len(payload["jti"]) <= 128
            or not 0 <= payload["iat"] < payload["exp"] <= 253402300799):
        raise ApiError("invalid_token", "Токен не задан или повреждён", status=401)
    current = int(now if now is not None else time.time())
    if payload["iat"] > current + 60 or payload["exp"] <= current:
        raise ApiError("token_expired", "Срок действия токена истёк", status=401)
    return payload


# --- роли ---------------------------------------------------------------

def has_role(user_role: str, required: str) -> bool:
    """admin удовлетворяет требованию operator; наоборот — нет."""
    if required == ROLE_OPERATOR:
        return user_role in ROLES
    if required == ROLE_ADMIN:
        return user_role == ROLE_ADMIN
    return False


def validate_role(role: str) -> str:
    value = str(role or "").strip().lower()
    if value not in ROLES:
        raise ApiError("invalid_role",
                       "Роль должна быть admin или operator", status=422,
                       details={"allowed": list(ROLES)})
    return value


# --- секреты ------------------------------------------------------------

def secret_type(secret_ref: str | None) -> str | None:
    """Тип ссылки на секрет без значения: env / file / unknown / None."""
    if not secret_ref:
        return None
    text = str(secret_ref)
    if text.startswith("env:"):
        return "env"
    if text.startswith("file:"):
        return "file"
    return "unknown"


# --- пагинация ----------------------------------------------------------

def parse_pagination(limit: int | None, offset: int | None, *,
                     max_limit: int = MAX_PAGE_SIZE,
                     default_limit: int = DEFAULT_PAGE_SIZE) -> tuple[int, int]:
    """Нормализовать limit/offset с проверкой границ."""
    resolved_limit = default_limit if limit is None else int(limit)
    if resolved_limit < 1 or resolved_limit > max_limit:
        raise ApiError("invalid_pagination",
                       f"limit должен быть от 1 до {max_limit}", status=422)
    resolved_offset = 0 if offset is None else int(offset)
    if resolved_offset < 0:
        raise ApiError("invalid_pagination", "offset не может быть отрицательным", status=422)
    return resolved_limit, resolved_offset


def page_payload(items: list, total: int, limit: int, offset: int) -> dict:
    """Единый формат списка: данные, счётчик и параметры постраничной выдачи."""
    return {
        "items": items,
        "total": int(total),
        "limit": int(limit),
        "offset": int(offset),
        "has_more": int(offset) + len(items) < int(total),
    }


# --- ограничение частоты ------------------------------------------------

class RateLimiter:
    """Скользящее окно для чувствительных операций (запуск заданий)."""

    def __init__(self, max_events: int, window_seconds: int, max_keys: int = 4096):
        self.max_keys = max(1, int(max_keys))
        self.max_events = max(1, int(max_events))
        self.window_seconds = max(1, int(window_seconds))
        self._events: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> bool:
        moment = float(now if now is not None else time.monotonic())
        with self._lock:
            if key not in self._events and len(self._events) >= self.max_keys:
                self._events = {k:v for k,v in self._events.items() if v and moment-v[-1] < self.window_seconds}
                if len(self._events) >= self.max_keys: return False
            bucket = [t for t in self._events.get(key, [])
                      if moment - t < self.window_seconds]
            if len(bucket) >= self.max_events:
                self._events[key] = bucket
                return False
            bucket.append(moment)
            self._events[key] = bucket
            return True

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)
