"""HTTP readiness contract; simulated DB only (real DB checked in integration)."""
import os
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import api


class ApiReadinessTests(unittest.TestCase):
    def setUp(self):
        self.db = types.ModuleType("db")
        self.db.connect = MagicMock()
        self.db.assert_migrations_current = MagicMock()
        self.conn = self.db.connect.return_value.__enter__.return_value
        self.conn.execute.return_value.fetchone.return_value = (1,)
        self.env = patch.dict(os.environ, {
            "ITPROVISION_ENVIRONMENT": "production",
            "DATABASE_URL": "postgresql://itprovision_app:synthetic-only@postgres:5432/itprovision",
            "API_TOKEN_SECRET": "synthetic-only-" * 4,
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.modules = patch.dict(sys.modules, {"db": self.db})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.client = TestClient(api.app, raise_server_exceptions=False)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_ready_with_migration(self):
        response = self.client.get("/api/v1/ready")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "ready"})
        self.db.connect.assert_called_once_with()
        self.conn.execute.assert_called_once_with(
            "SELECT 1 FROM schema_migrations WHERE version=%s",
            ("010_publisher_creatium.sql",),
        )

    def test_missing_migration_not_ready(self):
        self.conn.execute.return_value.fetchone.return_value = None
        response = self.client.get("/api/v1/ready")
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["error"]["code"], "not_ready")

    def test_database_unavailable_not_ready_without_secret(self):
        self.db.connect.side_effect = RuntimeError("synthetic-sensitive-error")
        response = self.client.get("/api/v1/ready")
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["error"]["code"], "not_ready")
        self.assertNotIn("synthetic-sensitive-error", response.text)
        self.assertEqual(self.client.get("/api/v1/health").status_code, 200)
