"""Read-only migration-gate unit tests; no database or Docker is used."""
import unittest
from unittest.mock import MagicMock, patch

import db


def fake_connection(applied=(), journal="schema_migrations"):
    conn = MagicMock()
    conn.__enter__.return_value = conn

    def execute(statement, *_args):
        cursor = MagicMock()
        if "to_regclass" in statement:
            cursor.fetchone.return_value = {"table_name": journal}
        elif "SELECT version FROM public.schema_migrations" in statement:
            cursor.fetchall.return_value = [{"version": value} for value in applied]
        return cursor

    conn.execute.side_effect = execute
    return conn


class MigrationGateTests(unittest.TestCase):
    def setUp(self):
        manifest = patch("db.migration_payloads", return_value={"001_initial.sql": "", "002_followup.sql": ""})
        self.addCleanup(manifest.stop)
        manifest.start()

    def test_missing_journal_fails_closed(self):
        conn = fake_connection(journal=None)
        with patch("db.connect", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "не инициализирована"):
                db.assert_migrations_current()

    def test_missing_or_unexpected_versions_fail_closed(self):
        conn = fake_connection(applied=("001_initial.sql", "099_unknown.sql"))
        with patch("db.connect", return_value=conn):
            with self.assertRaisesRegex(RuntimeError, "не применены"):
                db.assert_migrations_current()

    def test_complete_schema_passes(self):
        conn = fake_connection(applied=("001_initial.sql", "002_followup.sql"))
        with patch("db.connect", return_value=conn), \
             patch("db._migration_schema_is_present", return_value=True):
            db.assert_migrations_current()

    def test_schema_drift_fails_closed(self):
        conn = fake_connection(applied=("001_initial.sql", "002_followup.sql"))
        with patch("db.connect", return_value=conn), \
             patch("db._migration_schema_is_present", side_effect=(True, False)):
            with self.assertRaisesRegex(RuntimeError, "не соответствует фактической схеме"):
                db.assert_migrations_current()


if __name__ == "__main__":
    unittest.main()
