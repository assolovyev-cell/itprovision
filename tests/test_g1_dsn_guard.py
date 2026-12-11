"""Hermetic DSN checks. No sockets or database connections are used."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from config_guard import database_dsn, cluster_id


class DsnGuardTests(unittest.TestCase):
    app = "postgresql://itprovision_app:synthetic%40password@postgres:5432/itprovision"
    prod = {"ITPROVISION_ENVIRONMENT": "production", "DATABASE_URL": app}

    def test_runtime_accepts_only_explicit_expected_target(self):
        self.assertEqual(database_dsn(self.prod), self.app)
        for override in (
            {"ITPROVISION_ENVIRONMENT": ""},
            {"DATABASE_URL": ""},
            {"DATABASE_URL": self.app.replace("itprovision_app", "itprovision")},
            {"DATABASE_URL": self.app.replace("@postgres", "@wrong")},
            {"DATABASE_URL": self.app.replace("/itprovision", "/itprovision_test")},
            {"DATABASE_URL": self.app + "?host=wrong"},
            {"DATABASE_URL": self.app.replace("synthetic%40password", "itprovision_test_only")},
        ):
            with self.subTest(override=override), self.assertRaises(ValueError):
                database_dsn(self.prod | override)

    def test_no_environment_key_refuses_valid_dsn(self):
        with self.assertRaisesRegex(ValueError, "явный ITPROVISION_ENVIRONMENT"):
            database_dsn({"DATABASE_URL": self.app})

    def test_malformed_uri_never_leaks_details(self):
        for value in ("not-a-uri", "postgresql://itprovision_app:a@postgres:bad/itprovision",
                      "postgresql://itprovision_app:a@postgres:5432/itprovision?sslmode=disable"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "DSN"):
                database_dsn(self.prod | {"DATABASE_URL": value})

    def test_migrator_cannot_use_runtime_dsn(self):
        with self.assertRaises(ValueError):
            database_dsn(self.prod, purpose="migration")
        dsn = self.app.replace("itprovision_app", "itprovision_migrator")
        self.assertEqual(database_dsn(self.prod | {"DATABASE_URL": dsn}, purpose="migration"), dsn)

    def test_integration_requires_separate_database_role_and_mode(self):
        dsn = self.app.replace("itprovision_app", "itprovision_test_runner") + "_test"
        env = self.prod | {"DATABASE_URL": dsn, "ITPROVISION_DB_PURPOSE": "integration"}
        with self.assertRaises(ValueError):
            database_dsn(env)
        self.assertEqual(database_dsn(env | {"ITPROVISION_ENVIRONMENT": "test"}), dsn)
        self.assertEqual(cluster_id({"ITPROVISION_DB_CLUSTER_ID": "123456"}), "123456")
        with self.assertRaises(ValueError):
            cluster_id({})

    def test_secret_file_and_inline_are_mutually_exclusive(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "app.dsn"
            path.write_text(self.app + "\n", encoding="utf-8")
            env = {"ITPROVISION_ENVIRONMENT": "production", "DATABASE_URL_FILE": str(path)}
            self.assertEqual(database_dsn(env), self.app)
            with self.assertRaises(ValueError):
                database_dsn(env | {"DATABASE_URL": self.app})

    def test_error_does_not_disclose_password_or_uri(self):
        with self.assertRaises(ValueError) as error:
            database_dsn(self.prod | {"DATABASE_URL": self.app.replace("@postgres", "@elsewhere")})
        self.assertNotIn("synthetic", str(error.exception))
        self.assertNotIn("postgresql://", str(error.exception))
