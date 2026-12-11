"""Explicit PG16 acceptance. Never collected by unittest's test_*.py discovery."""
from contextlib import contextmanager
import ipaddress
import os
import sys
from uuid import uuid4

import psycopg
from psycopg import errors, sql

from config_guard import database_dsn
from db import connect, migration_payloads
from migration_service import approval, catalog, digest, run, verify_runtime_access


def acceptance_target(record):
    with connect(purpose="migration", read_only=True) as conn:
        with conn.cursor() as cur:
            cur.execute("""SELECT current_setting('server_version_num') AS version,
                                  host(inet_server_addr()) AS address, inet_server_port() AS port""")
            endpoint = cur.fetchone()
            if int(endpoint["version"]) // 10000 != 16 or endpoint["port"] != 5432:
                raise RuntimeError("Требуется одноразовый PG16 на проверенной цели")
            addr = ipaddress.ip_address(endpoint["address"])
            if not (addr.is_private or addr.is_loopback):
                raise RuntimeError("Требуется выделенная локальная сеть тестового проекта")
            cur.execute("""SELECT version, applied_at, xmin::text AS revision
                             FROM public.schema_migrations ORDER BY version""")
            ledger = cur.fetchall()
            if {r["version"] for r in ledger} != set(migration_payloads()):
                raise RuntimeError("Первичное применение должно быть подтверждено перед приёмкой")
            if digest(catalog(conn)) != record["approved_post_sha256"]:
                raise RuntimeError("Каталог не соответствует утверждённому POST-контракту")
            verify_runtime_access(conn)
            return str(addr), ledger


@contextmanager
def as_application(dsn, address):
    conn = psycopg.connect(dsn, hostaddr=address, options="-c search_path=public,pg_catalog")
    try:
        actual = conn.execute("SELECT session_user, current_user, current_database(), host(inet_server_addr())").fetchone()
        if actual != ("itprovision_app", "itprovision_app", "itprovision", address):
            raise RuntimeError("Неверная роль или тестовая цель")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def main():
    if os.getenv("ITPROVISION_ENVIRONMENT") != "test" or os.getenv("ITPROVISION_FINAL_PG16_PROBE") != "1":
        raise RuntimeError("Приёмка требует отдельно разрешённого одноразового проекта")
    record = approval()
    application_dsn = database_dsn(purpose="runtime", value=os.environ["ITPROVISION_PG16_APP_DSN"])
    address, before = acceptance_target(record)
    with as_application(application_dsn, address) as conn:
        conn.execute("SELECT id FROM public.sync_jobs WHERE FALSE FOR UPDATE")
    ddl_name = sql.Identifier("public", "g1_negative_probe_" + uuid4().hex)
    probes = {
        "DDL": sql.SQL("CREATE TABLE {} (id integer)").format(ddl_name),
        "TEMPORARY": "CREATE TEMP TABLE g1_temp_probe(id integer)",
        "ledger INSERT": "INSERT INTO public.schema_migrations(version) VALUES ('g1_negative_probe')",
        "ledger UPDATE": "UPDATE public.schema_migrations SET version=version WHERE FALSE",
        "ledger DELETE": "DELETE FROM public.schema_migrations WHERE FALSE",
        "SET ROLE": "SET ROLE itprovision_migrator",
    }
    for label, probe in probes.items():
        with as_application(application_dsn, address) as conn:
            try:
                conn.execute(probe)
            except errors.InsufficientPrivilege:
                print(f"PASS: {label} отклонено PostgreSQL")
            else:
                raise RuntimeError(f"FAIL: PostgreSQL допустил {label}; транзакция отменена")
    run()
    run()
    if acceptance_target(record) != (address, before):
        raise RuntimeError("Повторный запуск изменил journal или целевое состояние")
    print("PASS: Worker SELECT FOR UPDATE, граница DDL и ledger, два явных повторных запуска")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, KeyError, psycopg.Error) as exc:
        # Keep driver exceptions and DSN out of test evidence.
        print(str(exc) if type(exc) is RuntimeError else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
