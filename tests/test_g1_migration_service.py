"""Operational migration and integration guards, with no live PostgreSQL."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import db
import migration_service as gate
from tests import run_postgres_integration as runner


class OperationalGateTests(unittest.TestCase):
    def setUp(self):
        patches = {
            "approval": {"operator": "reviewer", "approval_reference": "review-1",
                         "cluster": "123", "manifest_sha256": "manifest",
                         "approved_pre_sha256": gate.digest({"relations": []}),
                         "approved_post_sha256": gate.digest({"relations": [{"relname": "schema_migrations"}]})},
            "migration_payloads": {"001_initial.sql": "-- mock only"},
        }
        for name, result in patches.items():
            mock = patch.object(gate, name, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        self.conn = MagicMock()
        self.conn.__enter__.return_value = self.conn

    def test_detected_drift_stops_before_execution(self):
        with patch.object(gate, "connect", return_value=self.conn), \
             patch.object(gate, "migration_lock"), \
             patch.object(gate, "catalog", return_value={"relations": [{"relname": "unexpected"}]}), \
             patch.object(gate, "apply_migration_payloads") as apply:
            with self.assertRaisesRegex(RuntimeError, "DRIFT"):
                gate.run()
            apply.assert_not_called()

    def test_wrong_post_state_stops_before_grants_and_propagates_rollback(self):
        with patch.object(gate, "connect", return_value=self.conn), \
             patch.object(gate, "migration_lock"), \
             patch.object(gate, "catalog", side_effect=[{"relations": []}, {"relations": [{"relname": "wrong"}]}]), \
             patch.object(gate, "apply_migration_payloads") as apply, \
             patch.object(gate, "verify_security") as security, \
             patch.object(gate, "grant_runtime_access") as grant:
            with self.assertRaisesRegex(RuntimeError, "контракт"):
                gate.run()
            apply.assert_called_once()
            security.assert_called_once_with(self.conn, table_rights={}, sequences=())
            grant.assert_not_called()
            self.assertIs(self.conn.__exit__.call_args.args[0], RuntimeError)

    def test_read_only_repeat_does_not_apply_payloads(self):
        self.conn.execute.return_value.fetchall.return_value = [{"version": "001_initial.sql"}]
        self.conn.execute.return_value.fetchone.return_value = {"permitted": True}
        with patch.object(gate, "connect", return_value=self.conn), \
             patch.object(gate, "migration_lock"), \
             patch.object(gate, "catalog", return_value={"relations": [{"relname": "schema_migrations"}]}), \
             patch.object(gate, "apply_migration_payloads") as apply, \
             patch.object(gate, "verify_runtime_access") as verify:
            gate.run()
            verify.assert_called_once_with(self.conn)
            apply.assert_not_called()


    def test_matching_pre_contract_still_blocks_unsafe_acl_before_ddl(self):
        with patch.object(gate, "connect", return_value=self.conn), \
             patch.object(gate, "migration_lock"), \
             patch.object(gate, "catalog", return_value={"relations": []}), \
             patch.object(gate, "verify_security", side_effect=RuntimeError("SECURITY_CONTRACT_MISMATCH")), \
             patch.object(gate, "apply_migration_payloads") as apply:
            with self.assertRaisesRegex(RuntimeError, "SECURITY_CONTRACT_MISMATCH"):
                gate.run()
            apply.assert_not_called()

    def test_repeat_refuses_acl_drift_with_matching_structural_digest(self):
        self.conn.execute.return_value.fetchall.return_value = [{"version": "001_initial.sql"}]
        with patch.object(gate, "connect", return_value=self.conn), \
             patch.object(gate, "migration_lock"), \
             patch.object(gate, "catalog", return_value={"relations": [{"relname": "schema_migrations"}]}), \
             patch.object(gate, "verify_runtime_access", side_effect=RuntimeError("SECURITY_CONTRACT_MISMATCH")), \
             patch.object(gate, "apply_migration_payloads") as apply:
            with self.assertRaisesRegex(RuntimeError, "SECURITY_CONTRACT_MISMATCH"):
                gate.run()
            apply.assert_not_called()


class ManifestAndTestRunnerTests(unittest.TestCase):
    def test_manifest_matches_packaged_baseline(self):
        self.assertEqual(len(db.migration_payloads()), 10)

    def test_extra_migration_is_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "G1-MIG-01").mkdir()
            (root / "G1-MIG-01" / gate.MANIFEST.name).write_bytes(gate.MANIFEST.read_bytes())
            (root / "migrations").mkdir()
            (root / "migrations" / "999_unapproved.sql").write_text("-- mock only", encoding="utf-8")
            with patch.object(db, "ROOT", root), self.assertRaisesRegex(RuntimeError, "состав файлов"):
                db.migration_payloads()

    def test_production_target_blocks_before_subprocess(self):
        env = {"ITPROVISION_ENVIRONMENT": "production", "ITPROVISION_DB_PURPOSE": "integration"}
        with patch.dict(os.environ, env, clear=True), patch.object(runner, "connect") as connect, \
             patch.object(runner.subprocess, "run") as child:
            with self.assertRaises(ValueError):
                runner.main()
            connect.assert_not_called()
            child.assert_not_called()

    def test_child_does_not_receive_admin_secret(self):
        test_dsn = "postgresql://itprovision_test_runner:synthetic@postgres:5432/itprovision_test"
        env = {"ITPROVISION_ENVIRONMENT": "test", "ITPROVISION_DB_PURPOSE": "integration",
               "ITPROVISION_DB_CLUSTER_ID": "123", "DATABASE_URL": test_dsn,
               "DATABASE_ADMIN_URL": "not for child", "POSTGRES_PASSWORD": "not for child"}
        with patch.dict(os.environ, env, clear=True), patch.object(runner, "connect") as connect, \
             patch.object(runner.subprocess, "run", return_value=MagicMock(returncode=0)) as child:
            self.assertEqual(runner.main(), 0)
            connect.assert_called_once_with(purpose="integration")
            launched = child.call_args.kwargs["env"]
            self.assertEqual(launched["DATABASE_URL"], test_dsn)
            self.assertNotIn("DATABASE_ADMIN_URL", launched)
            self.assertNotIn("POSTGRES_PASSWORD", launched)


class ConnectedIdentityTests(unittest.TestCase):
    def identity(self, database, role, **flags):
        keys = (
            "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls",
            "has_membership", "db_create", "db_temp", "schema_create", "any_schema_create",
            "owns_schema", "owns_relation", "owns_routine", "owns_database",
        )
        return dict.fromkeys(keys, False) | flags | {
            "database": database, "login_name": role, "role_name": role,
        }

    def test_runtime_cannot_use_role_with_schema_creation(self):
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = self.identity(
            "itprovision", "itprovision_app", any_schema_create=True,
        )
        with patch.object(db, "database_dsn"), \
             patch.object(db, "database_target", return_value=("itprovision", "itprovision_app")), \
             patch.object(db.psycopg, "connect", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "полномочия"):
                db.connect(purpose="runtime")
            conn.close.assert_called_once()

    def test_migration_rejects_mismatched_cluster_after_connect(self):
        conn = MagicMock()
        conn.execute.return_value.fetchone.side_effect = [
            self.identity("itprovision", "itprovision_migrator"), {"cluster": "999"},
        ]
        with patch.object(db, "database_dsn"), patch.object(db, "cluster_id", return_value="123"), \
             patch.object(db, "database_target", return_value=("itprovision", "itprovision_migrator")), \
             patch.object(db.psycopg, "connect", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "идентификатор кластера"):
                db.connect(purpose="migration")
            conn.close.assert_called_once()


class ApprovalBindingTests(unittest.TestCase):
    def test_wrong_cluster_approval_cannot_connect(self):
        import json
        with tempfile.TemporaryDirectory() as work:
            approval_file = Path(work) / "approval.json"
            approval_file.write_text(json.dumps({"cluster": "999"}), encoding="utf-8")
            env = {"ITPROVISION_MIGRATION_APPROVAL_FILE": str(approval_file),
                   "ITPROVISION_ENVIRONMENT": "production",
                   "ITPROVISION_DB_CLUSTER_ID": "123"}
            with patch.dict(os.environ, env, clear=True), patch.object(gate, "connect") as connect:
                with self.assertRaisesRegex(RuntimeError, "запись разрешения"):
                    gate.run()
                connect.assert_not_called()
