"""Production checks without database or network dependencies."""
from __future__ import annotations
import os
import math
import re
from pathlib import Path
from urllib.parse import urlsplit, quote, unquote
DEFAULT_TEST_PASSWORD = "itprovision_test_only"


def environment(environ=None):
    env = os.environ if environ is None else environ
    mode = env.get("ITPROVISION_ENVIRONMENT", "test")
    if mode not in {"test", "development", "production"}:
        raise ValueError("Недопустимый режим окружения")
    return mode


def invalid_secret(value):
    value = (value or "").strip().casefold()
    return not value or value.startswith("change_me") or value in {DEFAULT_TEST_PASSWORD, "test-token", "itprovision_dev_token_secret_change_me"}


def database_target(environ=None, *, purpose=None):
    env = os.environ if environ is None else environ
    if not env.get("ITPROVISION_ENVIRONMENT"):
        raise ValueError("Требуется явный ITPROVISION_ENVIRONMENT")
    mode = environment(env)
    purpose = purpose or env.get("ITPROVISION_DB_PURPOSE", "runtime")
    if purpose == "integration" and mode == "test":
        return ("itprovision_test", "itprovision_test_runner")
    if purpose == "migration":
        return ("itprovision", "itprovision_migrator")
    if purpose == "runtime":
        return ("itprovision", "itprovision_app")
    raise ValueError("Недопустимое назначение подключения PostgreSQL")


def database_dsn(environ=None, *, purpose=None, value=None):
    env = os.environ if environ is None else environ
    database, user = database_target(env, purpose=purpose)
    mode = environment(env)
    if value is None:
        value, path = env.get("DATABASE_URL"), env.get("DATABASE_URL_FILE")
        if value is not None and path:
            raise ValueError("Задайте один источник DATABASE_URL")
        if path:
            try:
                value = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
            except (OSError, UnicodeError):
                raise ValueError("Не удалось прочитать файл DATABASE_URL") from None
    host = env.get("ITPROVISION_DB_HOST", "postgres")
    try:
        if not value or any(c.isspace() or ord(c) < 32 for c in value) or "?" in value or "#" in value:
            raise ValueError
        parsed = urlsplit(value)
        password = unquote(parsed.password or "")
        if (
            parsed.scheme not in {"postgresql", "postgres"} or not host
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", host)
            or parsed.hostname != host.lower()
            or parsed.port not in (None, 5432)
            or parsed.username != user or parsed.path != f"/{database}"
            or parsed.netloc.count("@") != 1 or not password
            or any(ord(c) < 32 for c in password)
        ):
            raise ValueError
    except ValueError:
        raise ValueError("PostgreSQL: DSN не соответствует разрешённым хосту, базе или роли") from None
    if mode == "production" and invalid_secret(password):
        raise ValueError("PostgreSQL: тестовый пароль запрещён в production")
    # Return a canonical URI, so the driver sees the same target we validated.
    return f"postgresql://{user}:{quote(password, safe='')}@{host.lower()}:5432/{database}"


def cluster_id(environ=None):
    env = os.environ if environ is None else environ
    value = env.get("ITPROVISION_DB_CLUSTER_ID", "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ValueError("Требуется подтверждённый идентификатор кластера PostgreSQL")
    return value


def db_problems(database_url=None, environ=None):
    try:
        database_dsn(environ, value=database_url)
    except ValueError as exc:
        return [str(exc)]
    return []


def supplier_problems(base_url, key, verify_tls=True, environ=None):
    env = os.environ if environ is None else environ
    if environment(env) != "production":
        return []
    problems = []
    try:
        p = urlsplit(base_url or "")
        allowed = {x.strip().lower() for x in env.get("OCS_ALLOWED_HOSTS", "connector.b2b.ocs.ru").split(",") if x.strip()}
        if p.scheme != "https" or p.hostname not in allowed or p.username or p.password or p.query or p.fragment or p.path not in {"", "/"} or p.port not in {None, 443} or not verify_tls or "mock" in (p.hostname or ""):
            problems.append("OCS_BASE_URL/TLS: требуется разрешённый HTTPS endpoint, не mock")
    except ValueError:
        problems.append("Некорректный OCS_BASE_URL")
    if invalid_secret(key):
        problems.append("OCS_API_KEY отсутствует или является тестовым/шаблонным")
    return problems


def production_problems(database_url=None, environ=None):
    """Legacy explicit combined check retained for existing callers/tests."""
    env = os.environ if environ is None else environ
    problems = db_problems(database_url, env)
    if problems or environment(env) != "production":
        return problems
    return supplier_problems(env.get("OCS_BASE_URL"), env.get("OCS_API_KEY"), environ=env)


def reject(problems):
    if problems:
        raise ValueError("Продакшен-конфигурация некорректна: " + "; ".join(problems))


def assert_production_ready(database_url=None):
    reject(production_problems(database_url))


def assert_db_ready():
    reject(db_problems())


def assert_api_ready():
    assert_db_ready()
    if environment() == "production":
        from security_policy import supplier_policy
        supplier_policy()
        secret = os.getenv("API_TOKEN_SECRET", "")
        reject(["API_TOKEN_SECRET: требуется непустой нешаблонный секрет длиной не менее 32 символов"] if invalid_secret(secret) or len(secret) < 32 else [])


def assert_supplier_ready(base_url, key, verify_tls=True):
    reject(supplier_problems(base_url, key, verify_tls))


def assert_poll_ready(name, default):
    assert_db_ready()
    if environment() == "production":
        try:
            value = int(os.getenv(name, str(default)))
            if value < 1:
                raise ValueError
        except ValueError:
            raise ValueError(f"Некорректный интервал {name}") from None


def assert_worker_ready():
    assert_poll_ready("WORKER_POLL_SECONDS", 5)
    if environment() == "production":
        from security_policy import supplier_policy
        supplier_policy()
        try:
            quota = int(os.getenv("OCS_RATE_LIMIT_PER_HOUR", "200"))
            retries = int(os.getenv("OCS_RETRIES", "4"))
            pause = float(os.getenv("OCS_RETRY_BASE_SECONDS", "30"))
            if quota < 1 or retries < 0 or not math.isfinite(pause) or pause <= 0:
                raise ValueError
        except ValueError:
            raise ValueError("Некорректные параметры квоты/retry OCS") from None
