"""Supplier registry operations for ITProvision 0.6.1.

Secrets are never accepted as plaintext here. ``secret_ref`` points to a secret
provided by the deployment environment/secret manager.
"""
from __future__ import annotations

from typing import Any

from db import connect, jsonb
from supplier_validation import validate_secret_ref, validate_supplier_code, validate_timezone
from schedule_utils import compute_next_run, validate_cron

_AUTH_TYPES = {"none", "api_key", "bearer", "basic"}
_SCHEDULE_MODES = {"MANUAL", "INTERVAL", "CRON"}


def create_supplier(*, code: str, name: str, adapter_code: str,
                    environment: str = "production", is_active: bool = True,
                    config: dict[str, Any] | None = None) -> dict:
    code = validate_supplier_code(code)
    name = str(name or "").strip()
    adapter_code = str(adapter_code or "").strip().lower()
    if not name or len(name) > 200:
        raise ValueError("Название поставщика обязательно и не должно превышать 200 символов")
    if not adapter_code or len(adapter_code) > 64:
        raise ValueError("Необходимо указать корректный adapter_code")
    if environment not in {"test", "production"}:
        raise ValueError("environment должен быть test или production")
    with connect() as conn:
        row = conn.execute("""INSERT INTO suppliers
          (code,name,adapter_code,environment,is_active,operational_status,config)
          VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
          (code, name, adapter_code, environment, bool(is_active),
           "active" if is_active else "disabled", jsonb(config or {}))).fetchone()
        conn.execute("INSERT INTO supplier_sync_settings(supplier_id) VALUES (%s) ON CONFLICT (supplier_id) DO NOTHING", (row["id"],))
        return row


def get_supplier(supplier_id: int) -> dict | None:
    with connect() as conn:
        return conn.execute("""SELECT s.*, c.base_url,c.auth_type,c.secret_ref,c.timeout_seconds,c.verify_tls,
          ss.schedule_mode,ss.interval_minutes,ss.cron_expression,ss.timezone,ss.next_run_at,
          ss.enabled AS schedule_enabled,ss.job_timeout_seconds,ss.max_attempts,ss.retry_backoff_seconds
          FROM suppliers s
          LEFT JOIN supplier_connections c ON c.supplier_id=s.id
          LEFT JOIN supplier_sync_settings ss ON ss.supplier_id=s.id
          WHERE s.id=%s""", (supplier_id,)).fetchone()


def list_suppliers(*, include_disabled: bool = True) -> list[dict]:
    where = "" if include_disabled else "WHERE s.is_active=TRUE"
    with connect() as conn:
        return conn.execute(f"""SELECT s.id,s.code,s.name,s.adapter_code,s.environment,s.is_active,
          s.operational_status,s.reliability_score,s.priority,s.created_at,s.updated_at,
          ss.schedule_mode,ss.interval_minutes,ss.cron_expression,ss.timezone,ss.next_run_at,
          ss.enabled AS schedule_enabled
          FROM suppliers s LEFT JOIN supplier_sync_settings ss ON ss.supplier_id=s.id
          {where} ORDER BY s.priority,s.name""").fetchall()


def set_supplier_enabled(supplier_id: int, enabled: bool) -> dict:
    status = "active" if enabled else "disabled"
    with connect() as conn:
        row = conn.execute("""UPDATE suppliers SET is_active=%s,operational_status=%s,updated_at=now()
          WHERE id=%s RETURNING id,code,name,is_active,operational_status""",
          (bool(enabled), status, supplier_id)).fetchone()
        if row is None:
            raise ValueError("Поставщик не найден")
        if not enabled:
            conn.execute("UPDATE supplier_sync_settings SET enabled=FALSE,next_run_at=NULL,updated_at=now() WHERE supplier_id=%s", (supplier_id,))
        return row


def set_operational_status(supplier_id: int, status: str) -> dict:
    if status not in {"active", "disabled", "error", "blocked"}:
        raise ValueError("Недопустимый статус поставщика")
    with connect() as conn:
        row = conn.execute("""UPDATE suppliers SET operational_status=%s,
          is_active=CASE WHEN %s='active' THEN TRUE WHEN %s='disabled' THEN FALSE ELSE is_active END,updated_at=now() WHERE id=%s
          RETURNING id,code,name,is_active,operational_status""", (status, status, status, supplier_id)).fetchone()
        if row is None:
            raise ValueError("Поставщик не найден")
        if status != "active":
            conn.execute("UPDATE supplier_sync_settings SET enabled=FALSE,next_run_at=NULL,updated_at=now() WHERE supplier_id=%s", (supplier_id,))
        return row


def save_connection(supplier_id: int, *, base_url: str | None = None,
                    auth_type: str = "none", secret_ref: str | None = None,
                    timeout_seconds: int = 30, verify_tls: bool = True,
                    extra_config: dict[str, Any] | None = None) -> dict:
    if auth_type not in _AUTH_TYPES:
        raise ValueError("Недопустимый тип авторизации")
    secret_ref = validate_secret_ref(secret_ref, auth_type)
    if not 1 <= int(timeout_seconds) <= 600:
        raise ValueError("timeout_seconds должен быть от 1 до 600")
    if base_url is not None and not (base_url.startswith("https://") or base_url.startswith("http://")):
        raise ValueError("base_url должен начинаться с http:// или https://")
    with connect() as conn:
        supplier = conn.execute("SELECT code, environment FROM suppliers WHERE id=%s", (supplier_id,)).fetchone()
        if not supplier:
            raise ValueError("Поставщик не найден")
        from config_guard import environment
        if secret_ref and (environment() == "production" or supplier["environment"] == "production"):
            from security_policy import allowed_ref
            allowed_ref(supplier["code"], secret_ref)
        return conn.execute("""INSERT INTO supplier_connections
          (supplier_id,base_url,auth_type,secret_ref,timeout_seconds,verify_tls,extra_config,updated_at)
          VALUES (%s,%s,%s,%s,%s,%s,%s,now())
          ON CONFLICT (supplier_id) DO UPDATE SET base_url=EXCLUDED.base_url,
          auth_type=EXCLUDED.auth_type,secret_ref=EXCLUDED.secret_ref,
          timeout_seconds=EXCLUDED.timeout_seconds,verify_tls=EXCLUDED.verify_tls,
          extra_config=EXCLUDED.extra_config,updated_at=now()
          RETURNING supplier_id,base_url,auth_type,secret_ref,timeout_seconds,verify_tls,extra_config""",
          (supplier_id, base_url, auth_type, secret_ref, int(timeout_seconds), bool(verify_tls), jsonb(extra_config or {}))).fetchone()


def save_sync_settings(supplier_id: int, *, schedule_mode: str = "MANUAL",
                       interval_minutes: int | None = None, cron_expression: str | None = None,
                       timezone: str = "UTC", enabled: bool = False,
                       job_timeout_seconds: int = 1800, max_attempts: int = 3,
                       retry_backoff_seconds: int = 30) -> dict:
    mode = str(schedule_mode).upper()
    if mode not in _SCHEDULE_MODES:
        raise ValueError("schedule_mode должен быть MANUAL, INTERVAL или CRON")
    timezone = validate_timezone(timezone)
    if mode == "INTERVAL" and (interval_minutes is None or not 5 <= int(interval_minutes) <= 10080):
        raise ValueError("interval_minutes должен быть от 5 до 10080")
    if mode == "CRON":
        validate_cron(str(cron_expression or ""), timezone)
    if mode == "MANUAL":
        interval_minutes = None
        cron_expression = None
        enabled = False
    elif mode == "INTERVAL":
        cron_expression = None
    elif mode == "CRON":
        interval_minutes = None
    if not 30 <= int(job_timeout_seconds) <= 86400:
        raise ValueError("job_timeout_seconds должен быть от 30 до 86400")
    if not 1 <= int(max_attempts) <= 10:
        raise ValueError("max_attempts должен быть от 1 до 10")
    if not 1 <= int(retry_backoff_seconds) <= 3600:
        raise ValueError("retry_backoff_seconds должен быть от 1 до 3600")
    next_run_at = compute_next_run(mode, interval_minutes=interval_minutes,
        cron_expression=cron_expression, timezone_name=timezone) if enabled else None
    with connect() as conn:
        supplier = conn.execute("SELECT is_active FROM suppliers WHERE id=%s", (supplier_id,)).fetchone()
        if supplier is None:
            raise ValueError("Поставщик не найден")
        if enabled and not supplier["is_active"]:
            raise ValueError("Нельзя включить расписание отключённого поставщика")
        return conn.execute("""INSERT INTO supplier_sync_settings
          (supplier_id,schedule_mode,interval_minutes,cron_expression,timezone,enabled,next_run_at,
           job_timeout_seconds,max_attempts,retry_backoff_seconds,updated_at)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
          ON CONFLICT (supplier_id) DO UPDATE SET schedule_mode=EXCLUDED.schedule_mode,
          interval_minutes=EXCLUDED.interval_minutes,cron_expression=EXCLUDED.cron_expression,
          timezone=EXCLUDED.timezone,enabled=EXCLUDED.enabled,next_run_at=EXCLUDED.next_run_at,
          job_timeout_seconds=EXCLUDED.job_timeout_seconds,max_attempts=EXCLUDED.max_attempts,
          retry_backoff_seconds=EXCLUDED.retry_backoff_seconds,updated_at=now()
          RETURNING *""", (supplier_id, mode, interval_minutes, cron_expression, timezone,
          bool(enabled), next_run_at, int(job_timeout_seconds), int(max_attempts), int(retry_backoff_seconds))).fetchone()
