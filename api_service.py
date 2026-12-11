"""Предметные операции HTTP API 0.6.4 поверх PostgreSQL.

Слой не зависит от FastAPI: те же операции используются HTTP-роутами и
интеграционным сценарием, поэтому поведение можно проверять без HTTP.

Требования: A-03 (секреты не возвращаются), A-04…A-12, A-15, A-16.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from api_core import ApiError, hash_password, secret_type, validate_role, verify_password

SUPPLIER_OPERATIONAL_STATUSES = ("active", "disabled", "error", "blocked")
JOB_STATUSES = ("pending", "running", "retry_wait", "success", "failed", "cancelled")
ACTIVE_JOB_STATUSES = ("pending", "running", "retry_wait")
SUPPLIER_COLUMNS = """s.id, s.code, s.name, s.adapter_code, s.environment, s.is_active,
       s.operational_status, s.created_at, s.updated_at,
       c.base_url, c.auth_type, c.secret_ref, c.timeout_seconds, c.verify_tls,
       ss.schedule_mode, ss.interval_minutes, ss.cron_expression, ss.timezone,
       ss.next_run_at, ss.enabled AS schedule_enabled"""


def _clean(value):
    """Привести значение к JSON-совместимому виду."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _row(row) -> dict:
    return {k: _clean(v) for k, v in dict(row).items()}


def _rows(rows) -> list:
    return [_row(r) for r in rows]


def mask_supplier(row: dict | None) -> dict | None:
    """Скрыть ссылку на секрет: наружу отдаётся только тип (env/file)."""
    if row is None:
        return None
    masked = dict(row)
    ref = masked.pop("secret_ref", None)
    masked["secret_type"] = secret_type(ref)
    return masked


# --- пользователи -------------------------------------------------------

def get_user(conn, username: str) -> dict | None:
    row = conn.execute("""SELECT id, username, password_hash, role, is_active,
        created_at, updated_at, last_login_at FROM api_users WHERE username=%s""",
        (str(username or ""),)).fetchone()
    return _row(row) if row else None


def list_users(conn) -> list:
    rows = conn.execute("""SELECT id, username, role, is_active, created_at,
        updated_at, last_login_at FROM api_users ORDER BY id""").fetchall()
    return _rows(rows)


def create_user(conn, *, username: str, password: str, role: str = "operator") -> dict:
    name = str(username or "").strip()
    if not name:
        raise ApiError("invalid_username", "Логин не может быть пустым", status=422)
    role = validate_role(role)
    encoded = hash_password(password)
    row = conn.execute("""INSERT INTO api_users (username, password_hash, role)
        VALUES (%s, %s, %s)
        ON CONFLICT (username) DO UPDATE SET password_hash=EXCLUDED.password_hash,
            role=EXCLUDED.role, is_active=TRUE, updated_at=now()
        RETURNING id, username, role, is_active, created_at, updated_at""",
        (name, encoded, role)).fetchone()
    return _row(row)


def set_user_active(conn, user_id: int, active: bool) -> dict:
    row = conn.execute("""UPDATE api_users SET is_active=%s, updated_at=now()
        WHERE id=%s RETURNING id, username, role, is_active""",
        (bool(active), int(user_id))).fetchone()
    if row is None:
        raise ApiError("user_not_found", "Пользователь не найден", status=404)
    return _row(row)


def authenticate_user(conn, username: str, password: str) -> dict | None:
    """Проверить логин и пароль. Неверные данные — None, без подробностей."""
    user = get_user(conn, username)
    if user is None or not user.get("is_active"):
        return None
    if not verify_password(password, user.get("password_hash") or ""):
        return None
    return user


def touch_login(conn, user_id: int) -> None:
    conn.execute("UPDATE api_users SET last_login_at=now() WHERE id=%s", (int(user_id),))


# --- поставщики ---------------------------------------------------------

def list_suppliers(conn, *, limit: int, offset: int, is_active: bool | None = None,
                   operational_status: str | None = None,
                   search: str | None = None) -> tuple[list, int]:
    where = []
    params: list = []
    if is_active is not None:
        where.append("s.is_active = %s")
        params.append(bool(is_active))
    if operational_status:
        where.append("s.operational_status = %s")
        params.append(str(operational_status))
    if search:
        where.append("(s.code ILIKE %s OR s.name ILIKE %s)")
        pattern = f"%{str(search)}%"
        params.extend([pattern, pattern])
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) AS n FROM suppliers s{clause}", params).fetchone()["n"]
    rows = conn.execute(f"""SELECT {SUPPLIER_COLUMNS}
        FROM suppliers s
        LEFT JOIN supplier_connections c ON c.supplier_id = s.id
        LEFT JOIN supplier_sync_settings ss ON ss.supplier_id = s.id
        {clause} ORDER BY s.code LIMIT %s OFFSET %s""",
        params + [int(limit), int(offset)]).fetchall()
    return [mask_supplier(_row(r)) for r in rows], int(total)


def get_supplier(conn, supplier_id: int) -> dict | None:
    row = conn.execute(f"""SELECT {SUPPLIER_COLUMNS}
        FROM suppliers s
        LEFT JOIN supplier_connections c ON c.supplier_id = s.id
        LEFT JOIN supplier_sync_settings ss ON ss.supplier_id = s.id
        WHERE s.id = %s""", (int(supplier_id),)).fetchone()
    return mask_supplier(_row(row)) if row else None


def create_supplier(conn, *, code: str, name: str, adapter_code: str,
                    environment: str = "production", is_active: bool = True,
                    config: dict | None = None) -> dict:
    from supplier_validation import validate_supplier_code

    normalized = validate_supplier_code(code)
    if not str(name or "").strip():
        raise ApiError("invalid_name", "Название поставщика обязательно", status=422)
    if not str(adapter_code or "").strip():
        raise ApiError("invalid_adapter", "Код адаптера обязателен", status=422)
    env = str(environment or "production").strip().lower()
    if env not in ("test", "production"):
        raise ApiError("invalid_environment", "environment должен быть test или production", status=422)
    from db import jsonb

    row = conn.execute("""INSERT INTO suppliers (code, name, adapter_code, environment, is_active, config)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, code, name, adapter_code, environment,
        is_active, operational_status, created_at, updated_at""",
        (normalized, str(name).strip(), str(adapter_code).strip(), env, bool(is_active),
         jsonb(config or {}))).fetchone()
    return _row(row)


def update_supplier(conn, supplier_id: int, *, name: str | None = None,
                    is_active: bool | None = None,
                    operational_status: str | None = None) -> dict:
    current = conn.execute("SELECT id, name, is_active, operational_status FROM suppliers WHERE id=%s",
                            (int(supplier_id),)).fetchone()
    if current is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    new_name = current["name"] if name is None else str(name).strip()
    if not new_name:
        raise ApiError("invalid_name", "Название поставщика обязательно", status=422)
    new_active = current["is_active"] if is_active is None else bool(is_active)
    new_status = current["operational_status"] if operational_status is None else str(operational_status)
    if new_status not in SUPPLIER_OPERATIONAL_STATUSES:
        raise ApiError("invalid_status",
                       f"operational_status должен быть одним из {', '.join(SUPPLIER_OPERATIONAL_STATUSES)}",
                       status=422)
    if new_status == "active":
        new_active = True
    elif new_status == "disabled":
        new_active = False
    row = conn.execute("""UPDATE suppliers SET name=%s, is_active=%s, operational_status=%s, updated_at=now()
        WHERE id=%s RETURNING id, code, name, adapter_code, environment, is_active,
        operational_status, created_at, updated_at""",
        (new_name, new_active, new_status, int(supplier_id))).fetchone()
    if new_active is False:
        conn.execute("""UPDATE supplier_sync_settings SET enabled=FALSE, next_run_at=NULL, updated_at=now()
            WHERE supplier_id=%s""", (int(supplier_id),))
    return _row(row)


def update_connection(conn, supplier_id: int, *, base_url: str | None = None,
                      auth_type: str | None = None, secret_ref: str | None = None,
                      timeout_seconds: int | None = None,
                      verify_tls: bool | None = None) -> dict:
    """Обновить подключение. secret_ref — только ссылка, значение не принимается."""
    from supplier_validation import validate_secret_ref

    supplier = conn.execute("SELECT code, environment FROM suppliers WHERE id=%s", (int(supplier_id),)).fetchone()
    if supplier is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    current = conn.execute("""SELECT base_url, auth_type, secret_ref, timeout_seconds, verify_tls
        FROM supplier_connections WHERE supplier_id=%s""", (int(supplier_id),)).fetchone()
    if current is None:
        # Подключения у поставщика может не быть: значения по умолчанию — как в схеме.
        current = {"base_url": None, "auth_type": "none", "secret_ref": None,
                   "timeout_seconds": 30, "verify_tls": True}
    new_auth = current["auth_type"] if auth_type is None else str(auth_type)
    if new_auth not in ("none", "api_key", "bearer", "basic"):
        raise ApiError("invalid_auth_type", "auth_type должен быть none, api_key, bearer или basic", status=422)
    new_ref = current["secret_ref"] if secret_ref is None else str(secret_ref)
    new_ref = validate_secret_ref(new_ref, new_auth)
    from config_guard import environment
    if new_ref and (environment() == "production" or supplier["environment"] == "production"):
        from security_policy import allowed_ref
        try: allowed_ref(supplier["code"], new_ref)
        except ValueError: raise ApiError("secret_reference_denied", "Ссылка на секрет запрещена", status=422) from None
    new_base = current["base_url"] if base_url is None else str(base_url)
    new_timeout = current["timeout_seconds"] if timeout_seconds is None else int(timeout_seconds)
    if not 1 <= int(new_timeout) <= 600:
        raise ApiError("invalid_timeout", "timeout_seconds должен быть от 1 до 600", status=422)
    new_verify = current["verify_tls"] if verify_tls is None else bool(verify_tls)
    row = conn.execute("""INSERT INTO supplier_connections
        (supplier_id, base_url, auth_type, secret_ref, timeout_seconds, verify_tls, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (supplier_id) DO UPDATE SET base_url=EXCLUDED.base_url,
            auth_type=EXCLUDED.auth_type, secret_ref=EXCLUDED.secret_ref,
            timeout_seconds=EXCLUDED.timeout_seconds, verify_tls=EXCLUDED.verify_tls,
            updated_at=now()
        RETURNING supplier_id, base_url, auth_type, timeout_seconds, verify_tls, updated_at""",
        (int(supplier_id), new_base, new_auth, new_ref, int(new_timeout), new_verify)).fetchone()
    result = _row(row)
    result["secret_type"] = secret_type(new_ref)
    return result


# --- расписания ---------------------------------------------------------

def get_schedule(conn, supplier_id: int) -> dict:
    row = conn.execute("""SELECT supplier_id, schedule_mode, interval_minutes, cron_expression,
        timezone, next_run_at, last_scheduled_at, max_parallel_jobs, job_timeout_seconds,
        max_attempts, retry_backoff_seconds, enabled, created_at, updated_at
        FROM supplier_sync_settings WHERE supplier_id=%s""", (int(supplier_id),)).fetchone()
    if row is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    return _row(row)


def put_schedule(conn, supplier_id: int, *, schedule_mode: str = "MANUAL",
                 interval_minutes: int | None = None, cron_expression: str | None = None,
                 timezone: str = "UTC", enabled: bool = False,
                 job_timeout_seconds: int = 1800, max_attempts: int = 3,
                 retry_backoff_seconds: int = 30) -> dict:
    from schedule_utils import compute_next_run, validate_cron
    from supplier_validation import validate_timezone

    mode = str(schedule_mode or "MANUAL").strip().upper()
    if mode not in ("MANUAL", "INTERVAL", "CRON"):
        raise ApiError("invalid_schedule_mode", "schedule_mode должен быть MANUAL, INTERVAL или CRON", status=422)
    tz = validate_timezone(timezone)
    if mode == "INTERVAL":
        if interval_minutes is None or not 5 <= int(interval_minutes) <= 10080:
            raise ApiError("invalid_interval", "interval_minutes должен быть от 5 до 10080", status=422)
        cron_expression = None
    elif mode == "CRON":
        if not str(cron_expression or "").strip():
            raise ApiError("invalid_cron", "cron_expression обязателен для режима CRON", status=422)
        validate_cron(str(cron_expression), tz)
        interval_minutes = None
    else:
        interval_minutes = None
        cron_expression = None
        enabled = False
    if not 30 <= int(job_timeout_seconds) <= 86400:
        raise ApiError("invalid_timeout", "job_timeout_seconds должен быть от 30 до 86400", status=422)
    if not 1 <= int(max_attempts) <= 10:
        raise ApiError("invalid_max_attempts", "max_attempts должен быть от 1 до 10", status=422)
    if not 1 <= int(retry_backoff_seconds) <= 3600:
        raise ApiError("invalid_backoff", "retry_backoff_seconds должен быть от 1 до 3600", status=422)
    supplier = conn.execute("SELECT is_active FROM suppliers WHERE id=%s", (int(supplier_id),)).fetchone()
    if supplier is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    if enabled and not supplier["is_active"]:
        raise ApiError("supplier_disabled", "Нельзя включить расписание отключённого поставщика", status=409)
    next_run_at = None
    if enabled:
        next_run_at = compute_next_run(mode, interval_minutes=interval_minutes,
                                       cron_expression=cron_expression, timezone_name=tz)
    row = conn.execute("""INSERT INTO supplier_sync_settings
        (supplier_id, schedule_mode, interval_minutes, cron_expression, timezone, enabled,
         next_run_at, job_timeout_seconds, max_attempts, retry_backoff_seconds, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        ON CONFLICT (supplier_id) DO UPDATE SET schedule_mode=EXCLUDED.schedule_mode,
            interval_minutes=EXCLUDED.interval_minutes, cron_expression=EXCLUDED.cron_expression,
            timezone=EXCLUDED.timezone, enabled=EXCLUDED.enabled, next_run_at=EXCLUDED.next_run_at,
            job_timeout_seconds=EXCLUDED.job_timeout_seconds, max_attempts=EXCLUDED.max_attempts,
            retry_backoff_seconds=EXCLUDED.retry_backoff_seconds, updated_at=now()
        RETURNING supplier_id, schedule_mode, interval_minutes, cron_expression, timezone,
            enabled, next_run_at, job_timeout_seconds, max_attempts, retry_backoff_seconds""",
        (int(supplier_id), mode, interval_minutes, cron_expression, tz, bool(enabled), next_run_at,
         int(job_timeout_seconds), int(max_attempts), int(retry_backoff_seconds))).fetchone()
    return _row(row)


# --- задания ------------------------------------------------------------

def enqueue_job(conn, supplier_id: int, *, job_type: str = "FULL_SYNC",
                actor: str = "api", slot: str | None = None) -> dict:
    """Поставить задание в очередь. Повтор в том же слоте возвращает то же задание."""
    if job_type != "FULL_SYNC":
        raise ApiError("unsupported_job_type", "Поддерживается только FULL_SYNC", status=422)
    supplier = conn.execute("""SELECT s.is_active, s.operational_status,
        ss.max_attempts, ss.job_timeout_seconds FROM suppliers s
        LEFT JOIN supplier_sync_settings ss ON ss.supplier_id = s.id WHERE s.id=%s""",
        (int(supplier_id),)).fetchone()
    if supplier is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    if not supplier["is_active"] or supplier["operational_status"] != "active":
        raise ApiError("supplier_not_active",
                       "Нельзя поставить задание отключённому или заблокированному поставщику", status=409)
    # Активное задание того же поставщика — конфликт: второй job не создаётся (T-06).
    active = conn.execute("""SELECT id, status FROM sync_jobs
        WHERE supplier_id=%s AND status = ANY(%s::text[]) LIMIT 1""",
        (int(supplier_id), list(ACTIVE_JOB_STATUSES))).fetchone()
    if active is not None:
        raise ApiError("job_already_active",
                       f"У поставщика уже есть активное задание {active['id']} ({active['status']})",
                       status=409, details={"job_id": str(active["id"]), "status": active["status"]})
    from worker import current_slot

    # Ключ идемпотентности по слоту: повтор в том же слоте не создаёт второе задание (A-16).
    key = f"api:{supplier_id}:{job_type}:{slot or current_slot()}"
    inserted = conn.execute("""INSERT INTO sync_jobs
        (supplier_id, job_type, status, trigger_source, priority, run_after, max_attempts,
         job_timeout_seconds, idempotency_key)
        VALUES (%s, %s, 'pending', 'api', 50, now(), %s, %s, %s)
        ON CONFLICT DO NOTHING RETURNING id, status""",
        (int(supplier_id), job_type, int(supplier["max_attempts"] or 3),
         int(supplier["job_timeout_seconds"] or 1800), key)).fetchone()
    if inserted is None:
        existing = conn.execute("SELECT id, status, idempotency_key FROM sync_jobs WHERE idempotency_key=%s",
                                (key,)).fetchone()
        if existing is not None:
            return _row(existing)
        raise ApiError("job_already_active", "Для поставщика уже существует активное задание", status=409)
    return _row(inserted)


def list_jobs(conn, *, limit: int, offset: int, status: str | None = None,
              supplier_id: int | None = None, job_type: str | None = None) -> tuple[list, int]:
    where = []
    params: list = []
    if status:
        if status not in JOB_STATUSES:
            raise ApiError("invalid_status", f"Неизвестный статус задания: {status}", status=422)
        where.append("status = %s")
        params.append(status)
    if supplier_id is not None:
        where.append("supplier_id = %s")
        params.append(int(supplier_id))
    if job_type:
        where.append("job_type = %s")
        params.append(str(job_type))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) AS n FROM sync_jobs{clause}", params).fetchone()["n"]
    rows = conn.execute(f"""SELECT id, supplier_id, job_type, status, trigger_source, priority,
        scheduled_at, run_after, started_at, finished_at, attempts, max_attempts,
        job_timeout_seconds, locked_by, lease_until, heartbeat_at, idempotency_key,
        error_message, created_at, updated_at
        FROM sync_jobs{clause}
        ORDER BY created_at DESC, priority LIMIT %s OFFSET %s""",
        params + [int(limit), int(offset)]).fetchall()
    return _rows(rows), int(total)


def get_job(conn, job_id: str) -> dict:
    row = conn.execute("""SELECT id, supplier_id, job_type, status, trigger_source, priority,
        scheduled_at, run_after, started_at, finished_at, attempts, max_attempts,
        job_timeout_seconds, locked_by, lease_until, heartbeat_at, idempotency_key,
        error_message, created_at, updated_at FROM sync_jobs WHERE id=%s""", (str(job_id),)).fetchone()
    if row is None:
        raise ApiError("job_not_found", "Задание не найдено", status=404)
    return _row(row)


def cancel_job(conn, job_id: str) -> dict:
    row = conn.execute("SELECT id, status FROM sync_jobs WHERE id=%s", (str(job_id),)).fetchone()
    if row is None:
        raise ApiError("job_not_found", "Задание не найдено", status=404)
    if row["status"] != "pending":
        raise ApiError("job_not_cancellable",
                       f"Отменить можно только ожидающее задание, текущий статус: {row['status']}",
                       status=409, details={"status": row["status"]})
    updated = conn.execute("""UPDATE sync_jobs SET status='cancelled', finished_at=now(), updated_at=now()
        WHERE id=%s AND status='pending' RETURNING id, supplier_id, job_type, status, finished_at""",
        (str(job_id),)).fetchone()
    if updated is None:
        raise ApiError("job_not_cancellable", "Задание уже взято в работу", status=409)
    return _row(updated)


# --- журнал и каталог ----------------------------------------------------

def list_sync_runs(conn, *, limit: int, offset: int, supplier_id: int | None = None,
                   status: str | None = None) -> tuple[list, int]:
    where = []
    params: list = []
    if supplier_id is not None:
        where.append("supplier_id = %s")
        params.append(int(supplier_id))
    if status:
        where.append("status = %s")
        params.append(str(status))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) AS n FROM supplier_sync_runs{clause}", params).fetchone()["n"]
    rows = conn.execute(f"""SELECT r.id, r.supplier_id, s.code AS supplier_code, r.status,
        r.started_at, r.finished_at, r.categories_count, r.products_count, r.offers_count,
        r.error, r.is_complete, r.sync_job_id
        FROM supplier_sync_runs r LEFT JOIN suppliers s ON s.id = r.supplier_id
        {clause} ORDER BY r.started_at DESC LIMIT %s OFFSET %s""",
        params + [int(limit), int(offset)]).fetchall()
    return _rows(rows), int(total)


def list_products(conn, *, limit: int, offset: int, search: str | None = None) -> tuple[list, int]:
    where = ""
    params: list = []
    if search:
        where = """ WHERE (m.canonical_name ILIKE %s OR m.brand ILIKE %s OR m.mpn ILIKE %s
            OR m.gtin ILIKE %s)"""
        pattern = f"%{str(search)}%"
        params = [pattern, pattern, pattern, pattern]
    total = conn.execute(f"SELECT count(*) AS n FROM master_products m{where}", params).fetchone()["n"]
    rows = conn.execute(f"""SELECT m.id, m.gtin, m.brand, m.model, m.mpn, m.canonical_name,
        m.created_at, m.updated_at,
        (SELECT count(*) FROM supplier_products sp WHERE sp.master_product_id = m.id) AS supplier_count,
        (SELECT p.retail_price FROM master_product_prices p
          WHERE p.master_product_id = m.id ORDER BY p.calculated_at DESC LIMIT 1) AS retail_price,
        (SELECT p.currency FROM master_product_prices p
          WHERE p.master_product_id = m.id ORDER BY p.calculated_at DESC LIMIT 1) AS currency,
        (SELECT p.status FROM master_product_prices p
          WHERE p.master_product_id = m.id ORDER BY p.calculated_at DESC LIMIT 1) AS price_status
        FROM master_products m{where} ORDER BY m.id LIMIT %s OFFSET %s""",
        params + [int(limit), int(offset)]).fetchall()
    return _rows(rows), int(total)


def get_product(conn, master_id: int) -> dict:
    row = conn.execute("""SELECT m.id, m.gtin, m.brand, m.model, m.mpn, m.canonical_name,
        m.created_at, m.updated_at FROM master_products m WHERE m.id=%s""",
        (int(master_id),)).fetchone()
    if row is None:
        raise ApiError("product_not_found", "Карточка не найдена", status=404)
    product = _row(row)
    product["prices"] = _rows(conn.execute("""SELECT p.currency, p.retail_price, p.status,
        p.selected_supplier_id, p.calculated_at FROM master_product_prices p
        WHERE p.master_product_id=%s ORDER BY p.currency""", (int(master_id),)).fetchall())
    product["supplier_products"] = _rows(conn.execute("""SELECT sp.id, sp.supplier_id,
        s.code AS supplier_code, sp.external_id, sp.brand, sp.name, sp.mpn
        FROM supplier_products sp JOIN suppliers s ON s.id = sp.supplier_id
        WHERE sp.master_product_id=%s ORDER BY sp.id""", (int(master_id),)).fetchall())
    product["match_decisions"] = _rows(conn.execute("""SELECT d.id, d.supplier_product_id,
        d.master_product_id, d.status, d.confidence, d.method, d.algorithm_version,
        d.explanation, d.decided_by, d.created_at, d.updated_at
        FROM product_match_decisions d WHERE d.master_product_id=%s ORDER BY d.id""",
        (int(master_id),)).fetchall())
    return product


def list_product_matches(conn, master_id: int, *, limit: int, offset: int) -> tuple[list, int]:
    if conn.execute("SELECT 1 FROM master_products WHERE id=%s", (int(master_id),)).fetchone() is None:
        raise ApiError("product_not_found", "Карточка не найдена", status=404)
    total = conn.execute("""SELECT count(*) AS n FROM product_match_decisions WHERE master_product_id=%s""",
                         (int(master_id),)).fetchone()["n"]
    rows = conn.execute("""SELECT d.id, d.supplier_product_id, d.master_product_id, d.status,
        d.confidence, d.method, d.algorithm_version, d.explanation, d.decided_by,
        d.created_at, d.updated_at FROM product_match_decisions d
        WHERE d.master_product_id=%s ORDER BY d.id LIMIT %s OFFSET %s""",
        (int(master_id), int(limit), int(offset))).fetchall()
    return _rows(rows), int(total)


def supplier_master_ids(conn, supplier_id: int) -> list[int]:
    rows = conn.execute("""SELECT DISTINCT master_product_id FROM supplier_products
        WHERE supplier_id=%s AND master_product_id IS NOT NULL""", (int(supplier_id),)).fetchall()
    return [int(r["master_product_id"]) for r in rows]


# --- мониторинг ---------------------------------------------------------

def monitoring_snapshot(conn) -> dict:
    scheduler = conn.execute("""SELECT component, instance_id, heartbeat_at, status, last_error,
        updated_at FROM sync_scheduler_state WHERE component='scheduler'""").fetchone()
    queue = {row["status"]: int(row["n"]) for row in conn.execute(
        "SELECT status, count(*) AS n FROM sync_jobs GROUP BY status").fetchall()}
    worker = conn.execute("""SELECT count(*) AS running,
        max(heartbeat_at) AS last_heartbeat, max(lease_until) AS lease_until
        FROM sync_jobs WHERE status='running'""").fetchone()
    last_run = conn.execute("""SELECT r.id, r.supplier_id, s.code AS supplier_code, r.status,
        r.started_at, r.finished_at, r.products_count, r.offers_count
        FROM supplier_sync_runs r LEFT JOIN suppliers s ON s.id = r.supplier_id
        ORDER BY r.started_at DESC LIMIT 1""").fetchone()
    counters = {row["name"]: int(row["n"]) for row in conn.execute("""SELECT 'suppliers' AS name, count(*) AS n FROM suppliers
        UNION ALL SELECT 'master_products', count(*) FROM master_products
        UNION ALL SELECT 'supplier_products', count(*) FROM supplier_products
        UNION ALL SELECT 'master_product_prices', count(*) FROM master_product_prices""").fetchall()}
    return {
        "scheduler": _row(scheduler) if scheduler else None,
        "queue": queue,
        "worker": _row(worker),
        "last_sync_run": _row(last_run) if last_run else None,
        "counters": counters,
        "generated_at": _clean(datetime.now(timezone.utc)),
    }
