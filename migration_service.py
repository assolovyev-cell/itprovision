"""Explicit, fail-closed entrypoint for the approved 001–010 batch."""
from hashlib import sha256
import json
import logging
import os
import sys
from pathlib import Path
import re

from psycopg import sql

from migration_security import APP as APP_ROLE, verify_security
from finance_profiles import FINANCE_VERSION

from config_guard import cluster_id, database_target
from db import ROOT, apply_migration_payloads, connect, migration_lock, migration_payloads, require_test_target

LOG = logging.getLogger("itprovision.migration")
MANIFEST = ROOT / "G1-MIG-01/G1_MIGRATION_SHA256_2.15.30.txt"

INSERT = frozenset("""
    api_users connector_requests currency_rates master_categories master_product_categories
    master_product_price_history master_product_prices master_products price_file_imports
    pricing_calculations product_match_decisions product_match_events supplier_categories
    supplier_category_mappings supplier_connections supplier_offer_prices supplier_offer_stocks
    supplier_offers supplier_price_history supplier_product_content supplier_products
    supplier_stock_history supplier_sync_runs supplier_sync_settings suppliers sync_jobs
    sync_scheduler_state
""".split())
UPDATE = frozenset("""
    api_users currency_rates master_categories master_product_prices price_file_imports
    product_match_decisions publisher_settings supplier_categories supplier_connections
    supplier_offer_prices supplier_offer_stocks supplier_offers supplier_product_content
    supplier_products supplier_sync_runs supplier_sync_settings suppliers sync_jobs sync_scheduler_state
""".split())
DELETE = frozenset({"master_product_categories", "supplier_category_mappings"})
READ = INSERT | UPDATE | DELETE | {"pricing_rules", "schema_migrations"}

CATALOG = {
    "relations": """SELECT c.relname, c.relkind, c.relpersistence, c.relrowsecurity,
                           c.relforcerowsecurity, c.relreplident, c.reloptions
                      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                     WHERE n.nspname='public' ORDER BY c.relname""",
    "columns": """SELECT c.relname, a.attnum, a.attname, format_type(a.atttypid,a.atttypmod) AS type,
                         a.attnotnull, a.attidentity, a.attgenerated,
                         COALESCE(coll.collname,'') AS collation,
                         pg_get_expr(d.adbin,d.adrelid) AS column_default
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    JOIN pg_attribute a ON a.attrelid=c.oid
                    LEFT JOIN pg_attrdef d ON (d.adrelid,d.adnum)=(a.attrelid,a.attnum)
                    LEFT JOIN pg_collation coll ON coll.oid=a.attcollation
                   WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')
                         AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""",
    "constraints": """SELECT c.relname, k.conname, k.convalidated, pg_get_constraintdef(k.oid) AS definition
                        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
                        JOIN pg_namespace n ON n.oid=c.relnamespace
                       WHERE n.nspname='public' ORDER BY c.relname,k.conname""",
    "indexes": """SELECT c.relname, i.indisvalid, i.indisready, i.indislive, pg_get_indexdef(c.oid) AS definition
                    FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
                    JOIN pg_namespace n ON n.oid=c.relnamespace
                   WHERE n.nspname='public' ORDER BY c.relname""",
    "routines": """SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS arguments,
                          p.prosecdef, pg_get_functiondef(p.oid) AS definition
                     FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                    WHERE n.nspname='public' AND p.prokind IN ('f','p','w') ORDER BY 1,2""",
    "triggers": """SELECT c.relname, t.tgname,t.tgenabled,pg_get_triggerdef(t.oid) AS definition
                     FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                     JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='public' AND NOT t.tgisinternal ORDER BY c.relname,t.tgname""",
    "sequences": """SELECT sequencename, data_type::text, start_value, min_value, max_value,
                           increment_by, cycle, cache_size
                      FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename""",
    "sequence_ownership": """SELECT seq.relname AS sequence, tbl.relname AS table_name,
                                    a.attname AS column_name, d.deptype
                               FROM pg_class seq JOIN pg_namespace n ON n.oid=seq.relnamespace
                               JOIN pg_depend d ON d.objid=seq.oid AND d.classid='pg_class'::regclass
                               JOIN pg_class tbl ON tbl.oid=d.refobjid AND d.refclassid='pg_class'::regclass
                               JOIN pg_attribute a ON (a.attrelid,a.attnum)=(tbl.oid,d.refobjsubid)
                              WHERE seq.relkind='S' AND n.nspname='public' AND d.deptype IN ('a','i')
                              ORDER BY seq.relname,tbl.relname,a.attname""",
    "other_objects": """SELECT pg_describe_object(d.classid,d.objid,d.objsubid) AS object
                          FROM pg_depend d
                          JOIN pg_namespace n ON d.refclassid='pg_namespace'::regclass AND d.refobjid=n.oid
                         WHERE n.nspname='public' AND d.classid NOT IN ('pg_class'::regclass,'pg_proc'::regclass)
                         ORDER BY 1""",
    "policies": """SELECT tablename, policyname, permissive, roles::text,cmd,qual,with_check
                     FROM pg_policies WHERE schemaname='public' ORDER BY tablename,policyname""",
}


def catalog(conn):
    return {key: conn.execute(query).fetchall() for key, query in CATALOG.items()}


def digest(payload):
    value = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(value.encode("utf-8")).hexdigest()


def implementation_digest():
    files = ("VERSION", "config_guard.py", "db.py", "migration_service.py",
             "migration_security.py", "compose.yaml", "compose.production.yaml", "compose.secrets.yaml",
             "G1-MIG-01/bootstrap_roles.psql")
    return digest({name: sha256((ROOT / name).read_bytes()).hexdigest() for name in files})


FINANCE_FILE = ROOT / "G1-MIG-01" / "candidates" / FINANCE_VERSION
FINANCE_SHA256 = "7dd3fdf5e9e3b604c04e6b6dab525a15ddb30cd381dc3e5dbfaa78d314bbae32"
FINANCE_TABLE = "finance_tax_profiles"


def finance_payload():
    raw = FINANCE_FILE.read_bytes()
    if sha256(raw).hexdigest() != FINANCE_SHA256:
        raise RuntimeError("Migration Gate: SHA-256 финансовой миграции не совпал")
    return raw.decode("utf-8")


def approval(*, finance=False):
    try:
        path = os.environ["ITPROVISION_MIGRATION_APPROVAL_FILE"]
        record = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError
        database, role = database_target(purpose="migration")
        bound = {
            "cluster": cluster_id(), "database": database, "role": role,
            "manifest_sha256": sha256(MANIFEST.read_bytes()).hexdigest(),
            "implementation_sha256": implementation_digest(),
            "release": f"{(ROOT / 'VERSION').read_text(encoding='utf-8').strip()}-g1-unified",
            "operation": "apply-001-010",
        }
        if finance:
            bound.update(operation="apply-finance-04", finance_sha256=FINANCE_SHA256)
        if any(record.get(k) != v for k, v in bound.items()):
            raise ValueError
        for key in ("approval_reference", "operator"):
            if not isinstance(record.get(key), str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", record[key]):
                raise ValueError
        for key in ("approved_pre_sha256", "approved_post_sha256"):
            if not isinstance(record.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", record[key]):
                raise ValueError
        return record
    except (KeyError, OSError, UnicodeError, ValueError):
        raise RuntimeError("Migration Gate: отсутствует проверяемая запись разрешения или контракт") from None


def runtime_privileges(table):
    return ["SELECT"] + [
        operation for operation, tables in (("INSERT", INSERT), ("UPDATE", UPDATE), ("DELETE", DELETE))
        if table in tables
    ]


def runtime_sequences(conn):
    return [
        row["sequence"] for row in conn.execute(CATALOG["sequence_ownership"]).fetchall()
        if row["table_name"] in INSERT
    ]


def grant_runtime_access(conn):
    for table in sorted(READ):
        conn.execute(sql.SQL("GRANT {} ON TABLE {} TO {}").format(
            sql.SQL(", ").join(map(sql.SQL, runtime_privileges(table))),
            sql.Identifier("public", table), sql.Identifier(APP_ROLE),
        ))
    for sequence in runtime_sequences(conn):
        conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE {} TO {}").format(
            sql.Identifier("public", sequence), sql.Identifier(APP_ROLE),
        ))


def verify_runtime_access(conn):
    verify_security(
        conn,
        table_rights={name: runtime_privileges(name) for name in READ},
        sequences=runtime_sequences(conn),
    )


def run():
    record = approval()
    payloads = migration_payloads()
    LOG.info("Gate: оператор=%s разрешение=%s кластер=%s manifest=%s", record["operator"],
             record["approval_reference"], record["cluster"], record["manifest_sha256"])
    with connect(purpose="migration") as conn:
        migration_lock(conn)
        current = catalog(conn)
        value = digest(current)
        if value == record["approved_post_sha256"]:
            applied = conn.execute("SELECT version FROM public.schema_migrations").fetchall()
            if {r["version"] for r in applied} != set(payloads):
                raise RuntimeError("Migration Gate: LEDGER_SCHEMA_CONFLICT")
            verify_runtime_access(conn)
            result = "уже применено"
        elif value == record["approved_pre_sha256"] and not any(current.values()):
            verify_security(conn, table_rights={}, sequences=())
            apply_migration_payloads(conn, payloads)
            if digest(catalog(conn)) != record["approved_post_sha256"]:
                raise RuntimeError("Migration Gate: итоговый контракт схемы не совпал")
            grant_runtime_access(conn)
            verify_runtime_access(conn)
            result = "применено"
        else:
            raise RuntimeError("Migration Gate: DRIFT_DETECTED_OR_UNAPPROVED_PRE_STATE")
    LOG.info("Migration Gate: %s", result)


def _applied_versions(conn):
    if not conn.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL AS ready").fetchone()["ready"]:
        raise RuntimeError("Migration Gate: LEDGER_SCHEMA_CONFLICT")
    return {r["version"] for r in conn.execute("SELECT version FROM public.schema_migrations").fetchall()}


def _verify_finance_access(conn):
    rights = {name: runtime_privileges(name) for name in READ}
    rights[FINANCE_TABLE] = ["SELECT", "INSERT"]
    verify_security(conn, table_rights=rights, sequences=runtime_sequences(conn))


def run_finance():
    record = approval(finance=True)
    base = set(migration_payloads())
    content = finance_payload()
    with connect(purpose="migration") as conn:
        migration_lock(conn)
        current = digest(catalog(conn))
        applied = _applied_versions(conn)
        if current == record["approved_post_sha256"] and applied == base | {FINANCE_VERSION}:
            _verify_finance_access(conn)
            return "already_applied"
        if current != record["approved_pre_sha256"] or applied != base:
            raise RuntimeError("Migration Gate: DRIFT_DETECTED_OR_UNAPPROVED_PRE_STATE")
        verify_runtime_access(conn)
        conn.execute(content)
        if digest(catalog(conn)) != record["approved_post_sha256"]:
            raise RuntimeError("Migration Gate: итоговый контракт финансовой схемы не совпал")
        conn.execute(sql.SQL("GRANT SELECT, INSERT ON TABLE {} TO {}").format(
            sql.Identifier("public", FINANCE_TABLE), sql.Identifier(APP_ROLE)))
        _verify_finance_access(conn)
        conn.execute("INSERT INTO public.schema_migrations(version) VALUES (%s)", (FINANCE_VERSION,))
        return "applied"


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        if sys.argv[1:] == ["--inspect-test-catalog"]:
            require_test_target()
            with connect(purpose="integration", read_only=True) as conn:
                snapshot = catalog(conn)
            print(json.dumps({"catalog_sha256": digest(snapshot), "catalog": snapshot}, ensure_ascii=False))
        elif sys.argv[1:] == ["--apply-fx-candidate"]:
            from fx_candidate import apply_candidate
            apply_candidate()
        elif sys.argv[1:] == ["--apply-finance"]:
            LOG.info("Finance Gate: %s", run_finance())
        elif sys.argv[1:]:
            raise RuntimeError("Migration Gate: неподдерживаемые параметры запуска")
        else:
            run()
    except Exception as exc:
        # Never emit libpq errors, credentials, or raw migration SQL.
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        LOG.error("Миграции остановлены (%s). Сверьте ledger и состояние БД до повторного запуска.", reason)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
