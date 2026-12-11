"""PostgreSQL queue worker. Scheduler enqueues; this process executes FULL_SYNC jobs."""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ocs_adapter import OcsAdapter
from ocs_client import OcsClient, OcsError
from config_guard import assert_supplier_ready, assert_worker_ready, environment

LOG = logging.getLogger("itprovision.worker")
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
SUPPORTED_JOB_TYPES = {"FULL_SYNC"}


def resolve_secret(secret_ref: str | None, environ=None) -> str | None:
    """Resolve env:/file: references.

    Supported references (ADR-018): `env:NAME` and `file:/path`. The
    deployment delivers secrets as files (Docker/Compose secrets are mounted
    to /run/secrets) or as environment variables. The `vault:` prefix was
    removed from the contract because no secret-manager connector is deployed.
    """
    if not secret_ref:
        return None
    environ = os.environ if environ is None else environ
    if secret_ref.startswith("env:"):
        name = secret_ref[4:]
        if not name:
            raise ValueError("Пустая ссылка на переменную окружения")
        value = environ.get(name)
        if not value:
            raise ValueError(f"Секрет из {secret_ref} не задан")
        return value
    if secret_ref.startswith("file:"):
        path = Path(secret_ref[5:])
        if not str(path):
            raise ValueError("Пустой путь к файлу секрета")
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise ValueError(f"Не удалось прочитать секрет из {path}: {exc}") from exc
        if not value:
            raise ValueError(f"Файл секрета {path} пуст")
        return value
    if secret_ref.startswith("vault:"):
        raise ValueError(
            "Ссылка vault: исключена из контракта (ADR-018): секрет поставляется "
            "через env: или file:, например file:/run/secrets/ocs_api_key"
        )
    raise ValueError("Недопустимый secret_ref: разрешены только env: и file:")


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, OcsError):
        # 0 — сетевой сбой, 408 — исчерпан лимит времени попытки,
        # 429 — лимит запросов у поставщика, 5xx — ошибка сервера.
        return exc.status in (0, 408, 429) or exc.status >= 500
    if isinstance(exc, (ValueError, NotImplementedError)):
        return False
    return True


def manual_job_key(supplier_id: int, job_type: str, slot: str) -> str:
    """Ключ идемпотентности ручного задания: поставщик + тип + временной слот."""
    return f"manual:{supplier_id}:{job_type}:{slot}"


def current_slot() -> str:
    """Текущий слот ручного запуска с точностью до минуты (UTC)."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M")


def enqueue_manual_job(supplier_id: int, *, job_type="FULL_SYNC", priority=50,
                       max_attempts=None, job_timeout_seconds=None, slot=None) -> dict:
    """Create an idempotency-safe manual job for an enabled supplier.

    Повторный вызов в пределах того же слота возвращает уже созданное задание,
    а не создаёт второе: это делает операцию безопасной при двойном клике
    и при ретрае клиента.
    """
    if job_type not in SUPPORTED_JOB_TYPES:
        raise ValueError(f"Тип задания {job_type} пока не поддерживается Worker 0.6.3")
    from db import connect
    key = manual_job_key(supplier_id, job_type, slot or current_slot())
    with connect() as conn:
        row = conn.execute("""SELECT s.is_active,s.operational_status,
          ss.max_attempts,ss.job_timeout_seconds FROM suppliers s
          JOIN supplier_sync_settings ss ON ss.supplier_id=s.id WHERE s.id=%s""", (supplier_id,)).fetchone()
        if row is None:
            raise ValueError("Поставщик не найден")
        if not row["is_active"] or row["operational_status"] != "active":
            raise ValueError("Нельзя поставить задание отключённому или заблокированному поставщику")
        inserted = conn.execute("""INSERT INTO sync_jobs
          (supplier_id,job_type,status,trigger_source,priority,run_after,max_attempts,
           job_timeout_seconds,idempotency_key)
          VALUES (%s,%s,'pending','manual',%s,now(),%s,%s,%s)
          ON CONFLICT DO NOTHING RETURNING id,status""",
          (supplier_id, job_type, int(priority), int(max_attempts or row["max_attempts"]),
           int(job_timeout_seconds or row["job_timeout_seconds"]), key)).fetchone()
        if inserted is None:
            # Совпадение по idempotency_key: повтор того же запроса — вернуть то же задание.
            existing = conn.execute(
                "SELECT id,status,idempotency_key FROM sync_jobs WHERE idempotency_key=%s",
                (key,)).fetchone()
            if existing is not None:
                return existing
            raise ValueError("Для поставщика уже существует активное задание")
        return inserted


def _recover_expired(conn) -> int:
    rows = conn.execute("""UPDATE sync_jobs j SET
      status=CASE WHEN j.attempts >= j.max_attempts THEN 'failed' ELSE 'retry_wait' END,
      run_after=CASE WHEN j.attempts >= j.max_attempts THEN j.run_after
        ELSE now()+make_interval(secs=>LEAST(COALESCE(ss.retry_backoff_seconds,30)*power(2,GREATEST(j.attempts-1,0)),3600)) END,
      finished_at=CASE WHEN j.attempts >= j.max_attempts THEN now() ELSE NULL END,
      error_message=left(COALESCE(j.error_message || E'\\n','') || 'Worker lease expired; job recovered',4000),
      locked_by=NULL,lease_until=NULL,heartbeat_at=NULL,updated_at=now()
      FROM supplier_sync_settings ss
      WHERE ss.supplier_id=j.supplier_id AND j.status='running'
        AND j.lease_until IS NOT NULL AND j.lease_until < now()
      RETURNING j.id""").fetchall()
    return len(rows)


def _claim_job(worker_id: str) -> dict | None:
    from db import connect
    with connect() as conn:
        # Jobs for suppliers disabled while waiting must not occupy the unique active slot.
        conn.execute("""UPDATE sync_jobs j SET status='cancelled',finished_at=now(),
          error_message='Supplier is disabled or not operational',updated_at=now()
          FROM suppliers s WHERE s.id=j.supplier_id
            AND j.status IN ('pending','retry_wait')
            AND (s.is_active=FALSE OR s.operational_status <> 'active')""")
        _recover_expired(conn)
        job = conn.execute("""SELECT j.*,s.code supplier_code,s.name supplier_name,
          s.adapter_code,s.environment,s.config supplier_config,
          c.base_url,c.auth_type,c.secret_ref,c.timeout_seconds,c.verify_tls,c.extra_config,
          ss.retry_backoff_seconds
          FROM sync_jobs j JOIN suppliers s ON s.id=j.supplier_id
          LEFT JOIN supplier_connections c ON c.supplier_id=s.id
          JOIN supplier_sync_settings ss ON ss.supplier_id=s.id
          WHERE j.status IN ('pending','retry_wait') AND j.run_after<=now()
            AND s.is_active=TRUE AND s.operational_status='active'
            AND (%s <> 'production' OR s.environment='production')
          ORDER BY j.priority,j.run_after,j.created_at
          LIMIT 1 FOR UPDATE OF j SKIP LOCKED""", (environment(),)).fetchone()
        if job is None:
            return None
        updated = conn.execute("""UPDATE sync_jobs SET status='running',attempts=attempts+1,
          started_at=COALESCE(started_at,now()),locked_by=%s,
          lease_until=now()+interval '90 seconds',
          heartbeat_at=now(),updated_at=now() WHERE id=%s RETURNING *""",
          (worker_id, job["id"])).fetchone()
        job.update(updated)
        return job


class _Heartbeat:
    def __init__(self, job_id, worker_id, interval):
        self.job_id, self.worker_id = job_id, worker_id
        self.interval = max(5, min(int(interval), 30))
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name=f"job-heartbeat-{job_id}", daemon=True)

    def _run(self):
        while not self.stop_event.wait(self.interval):
            try:
                from db import connect
                with connect() as conn:
                    row = conn.execute("""UPDATE sync_jobs SET heartbeat_at=now(),
                      lease_until=now()+interval '90 seconds',updated_at=now()
                      WHERE id=%s AND status='running' AND locked_by=%s RETURNING id""",
                      (self.job_id, self.worker_id)).fetchone()
                if row is None:
                    LOG.warning("Lease задания %s больше не принадлежит этому Worker", self.job_id)
                    return
            except Exception:
                LOG.error("Ошибка heartbeat для задания %s", self.job_id)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop_event.set()
        self.thread.join(timeout=self.interval + 2)


def _build_file_adapter(job: dict) -> tuple:
    """Адаптер поставщика «прайс-файл» (релиз 0.7.0, ADR-020)."""
    from adapters.file_price import FilePriceAdapter
    config = dict(job.get("supplier_config") or {})
    price_dir = config.get("price_dir") or os.getenv("ITPROVISION_PRICE_DIR", "/data/prices")
    config["price_dir"] = str(price_dir)
    city = str(config.get("shipment_city") or os.getenv("ITPROVISION_SHIPMENT_CITY", "Москва"))
    if config.get("import_profile") is not None:
        from adapters.mapped_price import MappedPriceAdapter
        return MappedPriceAdapter(job["supplier_code"], config["import_profile"], price_dir, city), city
    profile = str(config.get("profile") or "").strip().lower()
    if not profile:
        raise ValueError("В конфигурации поставщика не указан profile для файлового прайса")
    return FilePriceAdapter(profile=profile, config=config), city


def _build_ocs_adapter(job: dict, deadline: float | None = None) -> tuple[OcsAdapter, str]:
    if job["adapter_code"] != "ocs":
        raise NotImplementedError(f"Адаптер {job['adapter_code']} пока не подключён к Worker 0.6.3")
    auth_type = job.get("auth_type") or "none"
    if auth_type not in {"none", "api_key"}:
        raise ValueError(f"OCS Worker поддерживает auth_type none/api_key, получено: {auth_type}")
    if environment() == "production":
        from security_policy import read_supplier_secret
        ref = job.get("secret_ref")
        if not ref:
            raise ValueError("Explicit supplier secret reference required")
        api_key = read_supplier_secret(job.get("supplier_code"), ref)
    else:
        api_key = resolve_secret(job.get("secret_ref")) if job.get("secret_ref") else os.getenv("OCS_API_KEY")
    if not api_key:
        raise ValueError("Не задан API key OCS: настройте secret_ref env:/file: или OCS_API_KEY")
    extra = job.get("extra_config") or {}
    config = job.get("supplier_config") or {}
    city = extra.get("shipment_city") or config.get("shipment_city") or os.getenv("OCS_SHIPMENT_CITY")
    if not city:
        raise ValueError("Не задан shipment_city: extra_config.shipment_city или OCS_SHIPMENT_CITY")
    base_url = job.get("base_url") or config.get("base_url") or os.getenv("OCS_BASE_URL", "https://connector.b2b.ocs.ru")
    assert_supplier_ready(base_url, api_key, job.get("verify_tls") is not False)
    timeout = min(int(job.get("timeout_seconds") or 120), int(job.get("job_timeout_seconds") or 1800))
    client = OcsClient(api_key, base_url=base_url,
        max_per_hour=int(os.getenv("OCS_RATE_LIMIT_PER_HOUR", "200")),
        state_file=f"/tmp/itprovision-ocs-rate-{job['supplier_id']}.json",
        timeout=timeout, retries=int(os.getenv("OCS_RETRIES", "4")),
        retry_base_seconds=float(os.getenv("OCS_RETRY_BASE_SECONDS", "30")),
        verify_tls=(job.get("verify_tls") is not False), deadline=deadline)
    return OcsAdapter(client), str(city)


def _finish_job(job_id, worker_id, status, *, error=None, delay_seconds=0):
    from db import connect
    with connect() as conn:
        row = conn.execute("""UPDATE sync_jobs SET status=%s,
          run_after=CASE WHEN %s='retry_wait' THEN now()+make_interval(secs=>%s) ELSE run_after END,
          finished_at=CASE WHEN %s IN ('success','failed','cancelled') THEN now() ELSE NULL END,
          error_message=%s,locked_by=NULL,lease_until=NULL,heartbeat_at=NULL,updated_at=now()
          WHERE id=%s AND status='running' AND locked_by=%s RETURNING id,status""",
          (status, status, int(delay_seconds), status, type(error).__name__ if error else None, job_id, worker_id)).fetchone()
        if row is None:
            raise RuntimeError(f"Worker потерял lease задания {job_id}; результат не записан")
        return row


def _record_price_file_import(adapter, job: dict, result: dict) -> None:
    """Журнал разбора прайс-файла (0.7.0): файл, строки, курсы, пропуски."""
    report = getattr(adapter, "report", None)
    if report is None:
        return
    try:
        from db import connect, jsonb
        counters = report.summary()
        skipped = int(counters.get("skipped_count", 0))
        # Счётчики лежат во вложенном словаре counters["counters"] — иначе в журнал
        # попадал ноль вместо числа конвертаций (D-07).
        converted = int(counters.get("counters", {}).get("price_converted", 0))
        digest = ""
        try:
            digest = adapter.file_digest()
        except Exception:
            digest = ""
        rates = {}
        provider = getattr(adapter, "rate_provider", None)
        if provider is not None:
            rates = provider.describe()
        with connect() as conn:
            conn.execute("""INSERT INTO price_file_imports
              (supplier_id,profile_code,file_name,file_sha256,rows_total,rows_used,rows_skipped,
               prices_converted,rates,report,status)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (job.get("supplier_id"), getattr(adapter, "profile_code", ""),
                         getattr(adapter, "_file_name", "") or "", digest,
                         len(getattr(adapter, "_records", ()) or ()),
                         int(result.get("products", 0)), skipped,
                         converted, jsonb(rates), jsonb(counters),
                         "partial" if skipped else "success"))
    except Exception:
        LOG.error("Не удалось записать журнал разбора прайс-файла")


def execute_job(job: dict, worker_id: str = WORKER_ID) -> dict:
    from importer import import_supplier
    job_id = job["id"]
    if environment() == "production" and job.get("environment") != "production":
        raise ValueError("Тестовый поставщик запрещён в production")
    if job["job_type"] not in SUPPORTED_JOB_TYPES:
        raise NotImplementedError(f"Тип задания {job['job_type']} пока не поддержан")
    # Бюджет времени попытки: суммарно на весь многошаговый импорт,
    # а не на отдельный HTTP-запрос.
    budget = int(job.get("job_timeout_seconds") or 1800)
    deadline = time.monotonic() + budget
    if job["adapter_code"] == "file_price":
        adapter, city = _build_file_adapter(job)
    else:
        adapter, city = _build_ocs_adapter(job, deadline=deadline)
    result = import_supplier(adapter, city, environment=job["environment"],
        config=job.get("supplier_config") or {}, sync_job_id=job_id)
    _record_price_file_import(adapter, job, result)
    return result


def run_once(worker_id: str = WORKER_ID) -> bool:
    job = _claim_job(worker_id)
    if job is None:
        return False
    job_id = job["id"]
    LOG.info("Получено задание id=%s supplier=%s type=%s attempt=%s/%s",
             job_id, job["supplier_code"], job["job_type"], job["attempts"], job["max_attempts"])
    try:
        with _Heartbeat(job_id, worker_id, min(30, max(5, int(job["job_timeout_seconds"]) // 3))):
            result = execute_job(job, worker_id)
        _finish_job(job_id, worker_id, "success")
        LOG.info("Задание %s завершено", job_id)
    except Exception as exc:
        retry = is_retryable(exc) and int(job["attempts"]) < int(job["max_attempts"])
        delay = min(int(job["retry_backoff_seconds"] or 30) * (2 ** max(0, int(job["attempts"]) - 1)), 3600)
        status = "retry_wait" if retry else "failed"
        try:
            _finish_job(job_id, worker_id, status, error=exc, delay_seconds=delay)
        except Exception:
            LOG.error("Не удалось зафиксировать ошибку задания %s", job_id)
        LOG.error("Задание %s завершилось ошибкой; status=%s", job_id, status)
    return True


def install_stop_signals() -> None:
    """SIGTERM в Docker должен завершать службу так же мягко, как Ctrl+C.

    Текущее задание при этом освобождается по истечении lease и возвращается
    в очередь — механизм восстановления отрабатывает штатно.
    """
    def _handler(signum, _frame):
        raise KeyboardInterrupt(f"Получен сигнал {signum}")

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass


def run_worker() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_stop_signals()
    from db import assert_migrations_current
    assert_migrations_current()
    poll = max(1, int(os.getenv("WORKER_POLL_SECONDS", "5")))
    LOG.info("Worker запущен: id=%s poll=%ss", WORKER_ID, poll)
    while True:
        try:
            if not run_once():
                time.sleep(poll)
        except KeyboardInterrupt:
            LOG.info("Worker остановлен")
            return
        except Exception:
            LOG.error("Ошибка цикла Worker")
            time.sleep(poll)


def main():
    parser = argparse.ArgumentParser(description="ITProvision Sync Worker")
    parser.add_argument("--once", action="store_true", help="выполнить максимум одно задание и завершиться")
    args = parser.parse_args()
    assert_worker_ready()
    if args.once:
        from db import assert_migrations_current
        assert_migrations_current()
        logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
        run_once()
    else:
        run_worker()


if __name__ == "__main__":
    main()
