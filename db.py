"""PostgreSQL connection and versioned SQL migrations."""
from __future__ import annotations
from hashlib import sha256
import logging
import os
import re
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from config_guard import cluster_id, database_dsn, database_target

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("itprovision.db")
MIGRATION_LOCK_KEY = 7310622030
MIGRATION_LOCK_TIMEOUT = "10s"
MIGRATION_STATEMENT_TIMEOUT = "60s"


def connect(*, purpose=None, read_only=False, repeatable_read=False):
    purpose = purpose or os.getenv("ITPROVISION_DB_PURPOSE", "runtime")
    dsn = database_dsn(purpose=purpose)
    database, user = database_target(purpose=purpose)
    expected_cluster = cluster_id() if purpose in {"migration", "integration"} else None
    try:
        # Explicit driver options override inherited PGOPTIONS and make object resolution predictable.
        conn = psycopg.connect(dsn, row_factory=dict_row, options="-c search_path=public,pg_catalog")
    except psycopg.Error:
        raise RuntimeError("PostgreSQL: не удалось подключиться к разрешённой цели") from None
    try:
        if repeatable_read:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if read_only:
            conn.read_only = True
        identity = conn.execute(
            """SELECT current_database() AS database, session_user AS login_name,
                      current_user AS role_name, rolsuper, rolcreatedb, rolcreaterole,
                      rolreplication, rolbypassrls,
                      EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid) AS has_membership,
                      has_database_privilege(current_database(), 'CREATE') AS db_create,
                      has_database_privilege(current_database(), 'TEMPORARY') AS db_temp,
                      has_schema_privilege('public', 'CREATE') AS schema_create,
                      EXISTS (SELECT 1 FROM pg_namespace n WHERE has_schema_privilege(n.oid, 'CREATE'))
                          AS any_schema_create,
                      EXISTS (SELECT 1 FROM pg_namespace n WHERE n.nspowner = r.oid) AS owns_schema,
                      EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                               WHERE c.relowner=r.oid AND n.nspname='public') AS owns_relation,
                      EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                               WHERE p.proowner=r.oid AND n.nspname='public') AS owns_routine,
                      EXISTS (SELECT 1 FROM pg_database d WHERE d.datdba=r.oid) AS owns_database
                 FROM pg_roles r WHERE rolname = current_user"""
        ).fetchone()
        if (
            not identity or identity["database"] != database
            or identity["login_name"] != user or identity["role_name"] != user
            or any(identity[k] for k in ("rolsuper", "rolcreatedb", "rolcreaterole",
                                         "rolreplication", "rolbypassrls", "has_membership"))
            or (purpose == "runtime" and any(identity[k] for k in ("db_create", "db_temp", "any_schema_create", "owns_schema",
                                                                    "owns_relation", "owns_routine", "owns_database")))
        ):
            raise RuntimeError("PostgreSQL: фактическая база или полномочия роли не разрешены")
        if expected_cluster is not None:
            row = conn.execute("SELECT system_identifier::text AS cluster FROM pg_control_system()").fetchone()
            if not row or row["cluster"] != expected_cluster:
                raise RuntimeError("PostgreSQL: идентификатор кластера не совпадает")
        if purpose == "integration":
            isolated = conn.execute(
                """SELECT NOT EXISTS (
                     SELECT 1 FROM pg_database WHERE datallowconn AND NOT datistemplate
                     AND datname NOT IN ('postgres','itprovision_test')
                   ) AS isolated"""
            ).fetchone()
            if not isolated or not isolated["isolated"] or not identity["schema_create"]:
                raise RuntimeError("PostgreSQL: требуется выделенный тестовый кластер и тестовая схема")
        if purpose == "runtime":
            ledger = conn.execute(
                "SELECT to_regclass('public.schema_migrations') AS ledger"
            ).fetchone()
            if ledger and ledger["ledger"]:
                privileged = conn.execute(
                    """SELECT has_table_privilege('public.schema_migrations', 'INSERT,UPDATE,DELETE,TRUNCATE')
                           OR has_any_column_privilege('public.schema_migrations', 'INSERT,UPDATE')
                           AS can_write"""
                ).fetchone()
                if not privileged or privileged["can_write"]:
                    raise RuntimeError("PostgreSQL: прикладная роль может изменять журнал миграций")
        return conn
    except psycopg.Error:
        conn.close()
        raise RuntimeError("PostgreSQL: невозможно подтвердить идентичность подключения") from None
    except BaseException:
        conn.close()
        raise


def migration_payloads():
    """Load exact approved bytes once, so validation and execution use the same material."""
    manifest = ROOT / "G1-MIG-01" / "G1_MIGRATION_SHA256_2.15.30.txt"
    data = manifest.read_bytes()
    if sha256(data).hexdigest() != "480105a5869e20bb87f2aaad1fd76f80f00dc793eb1c25fc00f1d14237854b6d":
        raise RuntimeError("Migration Gate: SHA-256 манифеста не совпал")
    expected = dict((name, digest) for digest, name in (line.split() for line in data.decode().splitlines() if line.strip()))
    actual = {p.name: p for p in (ROOT / "migrations").glob("*.sql")}
    if actual.keys() != expected.keys():
        raise RuntimeError("Migration Gate: состав файлов не совпал с манифестом")
    payloads = {}
    for name in sorted(expected):
        content = actual[name].read_bytes()
        if sha256(content).hexdigest() != expected[name]:
            raise RuntimeError(f"Migration Gate: SHA-256 не совпал для {name}")
        payloads[name] = content.decode("utf-8")
    return payloads


def _normalise_definition(value: str) -> str:
    """Normalise PostgreSQL's harmless whitespace/quote/parenthesis formatting."""
    return re.sub(r'[\s"()]', "", value.lower())


def _publisher_schema_is_present(conn) -> bool:
    """Check the complete Publisher schema contract before skipping migration 010.

    The check intentionally covers every declared column's PostgreSQL type and
    nullability, all required named constraints (including their definitions),
    and all secondary indexes. A migration ledger row is not proof of schema health.
    """
    expected_columns = {
        "master_categories": {
            "id": ("bigint", True), "code": ("text", True), "name": ("text", True),
            "parent_id": ("bigint", False), "description": ("text", False),
            "is_active": ("boolean", True), "publish_enabled": ("boolean", True),
            "sort_order": ("integer", True), "created_at": ("timestamp with time zone", True),
            "updated_at": ("timestamp with time zone", True),
        },
        "master_product_categories": {
            "master_product_id": ("bigint", True), "category_id": ("bigint", True),
            "assigned_at": ("timestamp with time zone", True), "assigned_by": ("text", True),
        },
        "supplier_category_mappings": {
            "supplier_id": ("bigint", True), "supplier_category_external_id": ("text", True),
            "master_category_id": ("bigint", True), "is_active": ("boolean", True),
            "updated_at": ("timestamp with time zone", True), "updated_by": ("text", True),
        },
        "publisher_settings": {
            "id": ("smallint", True), "enabled": ("boolean", True),
            "currency": ("character(3)", True), "updated_at": ("timestamp with time zone", True),
            "updated_by": ("text", True),
        },
        "connector_requests": {
            "id": ("bigint", True), "dataset": ("text", True), "status_code": ("integer", True),
            "row_count": ("integer", True), "request_bytes": ("integer", True),
            "response_bytes": ("integer", True), "duration_ms": ("numeric(12,3)", True),
            "error_code": ("text", False), "created_at": ("timestamp with time zone", True),
        },
    }
    actual_columns = conn.execute("""SELECT c.relname AS table_name, a.attname AS column_name,
          format_type(a.atttypid, a.atttypmod) AS data_type, a.attnotnull AS not_null
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relkind IN ('r','p')
          AND a.attnum > 0 AND NOT a.attisdropped
          AND c.relname = ANY(%s)""", (list(expected_columns),)).fetchall()
    actual_column_map = {(r["table_name"], r["column_name"]): (r["data_type"], bool(r["not_null"]))
                         for r in actual_columns}
    for table, columns in expected_columns.items():
        for column, expected in columns.items():
            if actual_column_map.get((table, column)) != expected:
                return False

    expected_constraints = {
        ("master_categories", "master_categories_pkey"): ("p", "primarykeyid"),
        ("master_categories", "master_categories_code_key"): ("u", "uniquecode"),
        ("master_categories", "master_categories_parent_id_fkey"): ("f", "foreignkeyparent_idreferencesmaster_categoriesidondeleterestrict"),
        ("master_categories", "master_categories_parent_id_check"): ("c", "checkparent_idisnullorparent_id<>id"),
        ("master_product_categories", "master_product_categories_pkey"): ("p", "primarykeymaster_product_id,category_id"),
        ("master_product_categories", "master_product_categories_master_product_id_fkey"): ("f", "foreignkeymaster_product_idreferencesmaster_productsidondeletecascade"),
        ("master_product_categories", "master_product_categories_category_id_fkey"): ("f", "foreignkeycategory_idreferencesmaster_categoriesidondeleterestrict"),
        ("supplier_category_mappings", "supplier_category_mappings_pkey"): ("p", "primarykeysupplier_id,supplier_category_external_id"),
        ("supplier_category_mappings", "supplier_category_mappings_master_category_id_fkey"): ("f", "foreignkeymaster_category_idreferencesmaster_categoriesidondeleterestrict"),
        ("supplier_category_mappings", "supplier_category_mappings_supplier_category_fkey"): ("f", "foreignkeysupplier_id,supplier_category_external_idreferencessupplier_categoriessupplier_id,external_idondeletecascade"),
        ("publisher_settings", "publisher_settings_pkey"): ("p", "primarykeyid"),
        ("publisher_settings", "publisher_settings_id_check"): ("c", "checkid=1"),
        ("connector_requests", "connector_requests_pkey"): ("p", "primarykeyid"),
    }
    actual_constraints = conn.execute("""SELECT t.relname AS table_name, con.conname AS constraint_name,
          con.contype AS constraint_type, pg_get_constraintdef(con.oid) AS definition
        FROM pg_constraint con JOIN pg_class t ON t.oid=con.conrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname='public' AND t.relname = ANY(%s)""", (list(expected_columns),)).fetchall()
    actual_constraint_map = {
        (r["table_name"], r["constraint_name"]):
            (r["constraint_type"], _normalise_definition(r["definition"]))
        for r in actual_constraints
    }
    for key, expected in expected_constraints.items():
        if actual_constraint_map.get(key) != expected:
            return False

    expected_indexes = {
        "ix_master_categories_parent": "createindexix_master_categories_parentonpublic.master_categoriesusingbtreeparent_id,sort_order,name",
        "ix_master_categories_publish": "createindexix_master_categories_publishonpublic.master_categoriesusingbtreepublish_enabled,is_active",
        "ix_master_product_categories_category": "createindexix_master_product_categories_categoryonpublic.master_product_categoriesusingbtreecategory_id,master_product_id",
        "ix_supplier_category_mappings_master": "createindexix_supplier_category_mappings_masteronpublic.supplier_category_mappingsusingbtreemaster_category_id,is_active",
        "ix_connector_requests_created": "createindexix_connector_requests_createdonpublic.connector_requestsusingbtreecreated_atdesc",
        "ix_connector_requests_dataset": "createindexix_connector_requests_datasetonpublic.connector_requestsusingbtreedataset,created_atdesc",
    }
    actual_indexes = {r["indexname"]: _normalise_definition(r["indexdef"]) for r in conn.execute(
        "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' AND tablename = ANY(%s)",
        (list(expected_columns),)).fetchall()}
    return all(actual_indexes.get(name) == definition for name, definition in expected_indexes.items())


def _migration_schema_is_present(conn, version: str) -> bool:
    """Detect missing critical objects even when the migration ledger says applied."""
    if version == "005_scheduler_queue.sql":
        row = conn.execute("""SELECT
            to_regclass('public.sync_jobs') IS NOT NULL AS jobs_ok,
            to_regclass('public.sync_scheduler_state') IS NOT NULL AS state_ok""").fetchone()
        return bool(row and row["jobs_ok"] and row["state_ok"])
    if version == "007_secret_ref_contract.sql":
        row = conn.execute("""SELECT EXISTS (SELECT 1 FROM pg_constraint
            WHERE conname = 'supplier_connections_secret_ref_contract'
              AND conrelid = 'supplier_connections'::regclass) AS constraint_ok""").fetchone()
        return bool(row and row["constraint_ok"])
    if version == "006_worker_execution.sql":
        row = conn.execute("""SELECT
            EXISTS (SELECT 1 FROM information_schema.columns
              WHERE table_schema='public' AND table_name='supplier_sync_runs'
                AND column_name='sync_job_id') AS column_ok,
            to_regclass('public.ix_supplier_sync_runs_sync_job') IS NOT NULL AS index_ok""").fetchone()
        return bool(row and row["column_ok"] and row["index_ok"])
    if version == "010_publisher_creatium.sql":
        return _publisher_schema_is_present(conn)
    return True



def assert_migrations_current():
    """Fail closed unless the packaged migration set is already applied.

    This check is read-only. Only the dedicated migration command may change
    the database schema or migration journal.
    """
    expected = set(migration_payloads())
    with connect() as conn:
        journal = conn.execute(
            "SELECT to_regclass('public.schema_migrations') AS table_name"
        ).fetchone()
        if not journal or journal["table_name"] is None:
            raise RuntimeError(
                "Схема ITProvision не инициализирована: требуется отдельный запуск Migration Service"
            )

        applied = {
            row["version"]
            for row in conn.execute(
                "SELECT version FROM public.schema_migrations ORDER BY version"
            ).fetchall()
        }
        missing = sorted(expected - applied)
        from migration_service import FINANCE_VERSION
        has_finance = FINANCE_VERSION in applied
        unexpected = sorted(applied - expected - {FINANCE_VERSION})
        if missing or unexpected:
            details = []
            if missing:
                details.append("не применены: " + ", ".join(missing))
            if unexpected:
                details.append("неизвестные версии в журнале: " + ", ".join(unexpected))
            raise RuntimeError(
                "Схема БД не соответствует Backend; " + "; ".join(details)
                + ". Изменение схемы разрешено только через Migration Service."
            )

        invalid = [
            version for version in sorted(expected)
            if not _migration_schema_is_present(conn, version)
        ]
        if has_finance and not conn.execute("""SELECT
                  to_regclass('public.finance_tax_profiles') IS NOT NULL AS present""").fetchone()["present"]:
            invalid.append(FINANCE_VERSION)
        if invalid:
            raise RuntimeError(
                "Журнал миграций не соответствует фактической схеме для: "
                + ", ".join(invalid)
                + ". Требуется отдельная диагностика; автоматическое исправление запрещено."
            )


def migration_lock(conn):
    conn.execute("SET LOCAL application_name = 'itprovision-migrations'")
    conn.execute(f"SET LOCAL lock_timeout = '{MIGRATION_LOCK_TIMEOUT}'")
    conn.execute(f"SET LOCAL statement_timeout = '{MIGRATION_STATEMENT_TIMEOUT}'")
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))


def apply_migration_payloads(conn, payloads, *, repair_for_test=False):
    conn.execute("CREATE TABLE IF NOT EXISTS public.schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    for version, content in payloads.items():
        exists = conn.execute("SELECT 1 FROM public.schema_migrations WHERE version=%s", (version,)).fetchone()
        if exists:
            if _migration_schema_is_present(conn, version):
                continue
            if not repair_for_test:
                raise RuntimeError("Migration Gate: DRIFT_DETECTED")
        conn.execute(content)
        conn.execute("INSERT INTO public.schema_migrations(version) VALUES (%s) ON CONFLICT (version) DO NOTHING", (version,))
        LOG.info("Миграция %s выполнена в текущей транзакции", version)


def migrate():
    """Legacy regression path. Repair is allowed only on the confirmed test cluster."""
    require_test_target()
    payloads = migration_payloads()
    with connect(purpose="integration") as conn:
        migration_lock(conn)
        apply_migration_payloads(conn, payloads, repair_for_test=True)


def require_test_target():
    if os.getenv("ITPROVISION_DB_PURPOSE") != "integration":
        raise RuntimeError("Интеграционный запуск разрешён только в отдельном тестовом проекте")
    database_dsn(purpose="integration")
    cluster_id()


def jsonb(value):
    return Jsonb(value)
