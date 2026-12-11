"""Singleton scheduler: creates PostgreSQL jobs; never calls supplier APIs."""
from __future__ import annotations
import logging
import os
import socket
import uuid
from datetime import datetime, timezone
from apscheduler.schedulers.blocking import BlockingScheduler
import psycopg
from psycopg.rows import dict_row
from schedule_utils import next_after
from config_guard import assert_db_ready, database_dsn, assert_poll_ready

LOG = logging.getLogger("itprovision.scheduler")
ADVISORY_LOCK_KEY = 7310622026
INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _connect():
    assert_db_ready()
    return psycopg.connect(database_dsn(), row_factory=dict_row)


def enqueue_due_jobs(now: datetime | None = None, limit: int = 100) -> dict:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    queued = skipped = 0
    with _connect() as conn:
        rows = conn.execute("""
            SELECT ss.supplier_id, ss.schedule_mode, ss.interval_minutes,
                   ss.cron_expression, ss.timezone, ss.max_attempts,
                   ss.job_timeout_seconds, ss.next_run_at
              FROM supplier_sync_settings ss
              JOIN suppliers s ON s.id=ss.supplier_id
             WHERE ss.enabled=TRUE AND ss.schedule_mode IN ('INTERVAL','CRON')
               AND ss.next_run_at IS NOT NULL AND ss.next_run_at <= %s
               AND s.is_active=TRUE AND s.operational_status='active'
               AND (%s <> 'production' OR s.environment='production')
             ORDER BY ss.next_run_at, ss.supplier_id
             FOR UPDATE OF ss SKIP LOCKED
             LIMIT %s
        """, (now, os.getenv("ITPROVISION_ENVIRONMENT", "test"), int(limit))).fetchall()
        for row in rows:
            due = row["next_run_at"]
            slot = due.astimezone(timezone.utc).isoformat(timespec="seconds")
            key = f"schedule:{row['supplier_id']}:FULL_SYNC:{slot}"
            inserted = conn.execute("""
                INSERT INTO sync_jobs
                  (supplier_id,job_type,status,trigger_source,priority,scheduled_at,run_after,
                   max_attempts,job_timeout_seconds,idempotency_key)
                VALUES (%s,'FULL_SYNC','pending','schedule',100,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING
                RETURNING id
            """, (row["supplier_id"], due, now, row["max_attempts"],
                  row["job_timeout_seconds"], key)).fetchone()
            if inserted:
                queued += 1
            else:
                skipped += 1
            future = next_after(row["schedule_mode"], due, now,
                interval_minutes=row["interval_minutes"],
                cron_expression=row["cron_expression"], timezone_name=row["timezone"])
            conn.execute("""
                UPDATE supplier_sync_settings
                   SET last_scheduled_at=%s,next_run_at=%s,updated_at=now()
                 WHERE supplier_id=%s
            """, (due, future, row["supplier_id"]))
        conn.execute("""
            INSERT INTO sync_scheduler_state(component,instance_id,heartbeat_at,status,last_error,updated_at)
            VALUES ('scheduler',%s,%s,'running',NULL,now())
            ON CONFLICT(component) DO UPDATE SET instance_id=EXCLUDED.instance_id,
              heartbeat_at=EXCLUDED.heartbeat_at,status='running',last_error=NULL,updated_at=now()
        """, (INSTANCE_ID, now))
    return {"queued": queued, "skipped": skipped, "checked": len(rows)}


def run_scheduler() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from db import assert_migrations_current
    assert_migrations_current()
    # Keep this session open: PostgreSQL advisory lock is session-scoped.
    assert_poll_ready("SCHEDULER_POLL_SECONDS", 30)
    lock_conn = psycopg.connect(database_dsn(), autocommit=True)
    acquired = lock_conn.execute("SELECT pg_try_advisory_lock(%s)", (ADVISORY_LOCK_KEY,)).fetchone()[0]
    if not acquired:
        LOG.error("Другой Scheduler уже удерживает лидерскую блокировку; завершаемся")
        lock_conn.close()
        raise SystemExit(2)
    poll = max(5, int(os.getenv("SCHEDULER_POLL_SECONDS", "30")))
    scheduler = BlockingScheduler(timezone="UTC")
    def tick():
        try:
            result = enqueue_due_jobs()
            LOG.info("scheduler tick: %s", result)
        except Exception:
            LOG.exception("Ошибка Scheduler tick")
            try:
                with _connect() as conn:
                    conn.execute("""INSERT INTO sync_scheduler_state(component,instance_id,heartbeat_at,status,last_error,updated_at)
                      VALUES ('scheduler',%s,now(),'error','tick failed',now())
                      ON CONFLICT(component) DO UPDATE SET instance_id=EXCLUDED.instance_id,
                      heartbeat_at=now(),status='error',last_error='tick failed',updated_at=now()""", (INSTANCE_ID,))
            except Exception:
                LOG.exception("Не удалось записать состояние Scheduler")
    scheduler.add_job(tick, "interval", seconds=poll, id="enqueue_due_jobs",
                      max_instances=1, coalesce=True, misfire_grace_time=poll * 2)
    tick()
    LOG.info("Scheduler запущен; poll=%s sec; instance=%s", poll, INSTANCE_ID)
    try:
        scheduler.start()
    finally:
        try:
            lock_conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
        finally:
            lock_conn.close()


if __name__ == "__main__":
    run_scheduler()
