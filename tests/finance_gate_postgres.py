"""Actual Migration Service, on a dedicated production-shaped CI cluster only."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from db import assert_migrations_current, apply_migration_payloads, connect, migration_payloads
from migration_service import (FINANCE_SHA256, FINANCE_VERSION, MANIFEST, catalog, digest,
                               finance_payload, implementation_digest, run, run_finance)


class FinanceMigrationGate(unittest.TestCase):
    def test_clean_base_upgrade_rerun_acl_and_drift(self):
        self.assertEqual(os.getenv("ITPROVISION_CI_FINANCE_GATE"), "disposable-owner-fixture")
        self.assertEqual(os.getenv("ITPROVISION_ENVIRONMENT"), "test")
        self.assertEqual(os.getenv("ITPROVISION_DB_HOST"), "localhost")
        self.assertTrue(os.getenv("GITHUB_ACTIONS") == "true")
        # Capture test approval hashes from exact pinned DDL, then roll back.
        # Neither the caller environment nor the baseline database supplies arbitrary SQL.
        conn = connect(purpose="migration")
        try:
            empty = digest(catalog(conn))
            self.assertFalse(any(catalog(conn).values()))
            apply_migration_payloads(conn, migration_payloads())
            base = digest(catalog(conn))
            conn.execute(finance_payload())
            final = digest(catalog(conn))
        finally:
            conn.rollback()
            conn.close()
        with TemporaryDirectory() as work:
            approval = Path(work) / "approval.json"
            record = {"cluster": os.environ["ITPROVISION_DB_CLUSTER_ID"], "database": "itprovision",
                      "role": "itprovision_migrator", "approval_reference": "CI-MVP-FX-05",
                      "operator": "synthetic-ci", "manifest_sha256": sha256(MANIFEST.read_bytes()).hexdigest(),
                      "implementation_sha256": implementation_digest(),
                      "release": f"{Path('VERSION').read_text().strip()}-g1-unified"}
            with patch.dict(os.environ, {"ITPROVISION_MIGRATION_APPROVAL_FILE": str(approval)}):
                approval.write_text(json.dumps(record | dict(operation="apply-001-010",
                                  approved_pre_sha256=empty, approved_post_sha256=base)))
                run()
                run()
                approval.write_text(json.dumps(record | dict(operation="apply-finance-04", finance_sha256=FINANCE_SHA256,
                                  approved_pre_sha256=base, approved_post_sha256=final)))
                self.assertEqual(run_finance(), "applied")
                self.assertEqual(run_finance(), "already_applied")
                with patch.dict(os.environ, {"DATABASE_URL": os.environ["ITPROVISION_TEST_APP_DSN"]}):
                    assert_migrations_current()
                    with connect() as runtime:
                        rights = runtime.execute("""SELECT
                          has_table_privilege('public.finance_tax_profiles','SELECT') AS read,
                          has_table_privilege('public.finance_tax_profiles','INSERT') AS append,
                          has_table_privilege('public.finance_tax_profiles','UPDATE,DELETE,TRUNCATE') AS destructive,
                          has_schema_privilege('public','CREATE') AS ddl""").fetchone()
                        self.assertEqual(dict(rights), dict(read=True, append=True, destructive=False, ddl=False))
                with connect(purpose="migration") as migrator:
                    ledger = migrator.execute("SELECT version FROM schema_migrations WHERE version=%s", (FINANCE_VERSION,)).fetchall()
                    self.assertEqual(len(ledger), 1)
                    migrator.execute("ALTER TABLE finance_tax_profiles ADD COLUMN unexpected text")
                with self.assertRaisesRegex(RuntimeError, "DRIFT_DETECTED"):
                    run_finance()
