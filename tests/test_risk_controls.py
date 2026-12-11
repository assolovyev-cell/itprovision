"""Проверки средств контроля рисков R4, R5, R6 и идемпотентности ручных заданий.

Модуль не требует PostgreSQL: все проверки выполняются на чистом Python.
"""
import os
import time
import unittest

from config_guard import DEFAULT_TEST_PASSWORD, production_problems
from ocs_client import OcsClient, OcsError
from worker import current_slot, is_retryable, manual_job_key


class ProductionGuardTests(unittest.TestCase):
    """R5 и R6: продакшен не должен работать с тестовыми значениями."""

    def test_test_environment_is_not_blocked(self):
        problems = production_problems(
            "postgresql://itprovision_app:itprovision_test_only@postgres:5432/itprovision",
            environ={"ITPROVISION_ENVIRONMENT": "test"})
        self.assertEqual(problems, [])

    def test_production_rejects_default_password(self):
        problems = production_problems(
            f"postgresql://itprovision_app:{DEFAULT_TEST_PASSWORD}@postgres:5432/itprovision",
            environ={"ITPROVISION_ENVIRONMENT": "production",
                     "OCS_BASE_URL": "https://connector.b2b.ocs.ru",
                     "OCS_API_KEY": "secret"})
        self.assertTrue(any("тестовый пароль" in p for p in problems), problems)

    def test_production_rejects_mock_supplier(self):
        problems = production_problems(
            "postgresql://itprovision_app:secret@postgres:5432/itprovision",
            environ={"ITPROVISION_ENVIRONMENT": "production",
                     "OCS_BASE_URL": "http://mock-ocs:8099",
                     "OCS_API_KEY": "secret"})
        self.assertTrue(any("mock" in p for p in problems), problems)

    def test_production_requires_api_key(self):
        problems = production_problems(
            "postgresql://itprovision_app:secret@postgres:5432/itprovision",
            environ={"ITPROVISION_ENVIRONMENT": "production",
                     "OCS_BASE_URL": "https://connector.b2b.ocs.ru"})
        self.assertTrue(any("OCS_API_KEY" in p for p in problems), problems)

    def test_correct_production_config_has_no_problems(self):
        problems = production_problems(
            "postgresql://itprovision_app:secret@postgres:5432/itprovision",
            environ={"ITPROVISION_ENVIRONMENT": "production",
                     "OCS_BASE_URL": "https://connector.b2b.ocs.ru",
                     "OCS_API_KEY": "secret"})
        self.assertEqual(problems, [])


class JobBudgetTests(unittest.TestCase):
    """R4: лимит времени задания действует на весь многошаговый импорт."""

    def test_timeout_is_retryable(self):
        self.assertTrue(is_retryable(OcsError(408, "превышен лимит времени")))

    def test_client_errors_are_still_not_retryable(self):
        self.assertFalse(is_retryable(OcsError(400, "bad request")))

    def test_expired_deadline_blocks_request(self):
        client = OcsClient("key", base_url="http://127.0.0.1:1",
                           deadline=time.monotonic() - 1)
        with self.assertRaises(OcsError) as ctx:
            client.categories()
        self.assertEqual(ctx.exception.status, 408)

    def test_client_without_deadline_has_no_limit(self):
        client = OcsClient("key", base_url="http://127.0.0.1:1")
        self.assertIsNone(client.deadline)


class ManualJobIdempotencyTests(unittest.TestCase):
    """Повторный запуск задания в том же слоте не создаёт дубль."""

    def test_key_is_slot_based(self):
        self.assertEqual(manual_job_key(7, "FULL_SYNC", "20260606T1015"),
                         "manual:7:FULL_SYNC:20260606T1015")

    def test_same_slot_gives_same_key(self):
        self.assertEqual(manual_job_key(7, "FULL_SYNC", "20260606T1015"),
                         manual_job_key(7, "FULL_SYNC", "20260606T1015"))

    def test_different_supplier_gives_different_key(self):
        self.assertNotEqual(manual_job_key(7, "FULL_SYNC", "20260606T1015"),
                            manual_job_key(8, "FULL_SYNC", "20260606T1015"))

    def test_current_slot_format(self):
        self.assertRegex(current_slot(), r"^\d{8}T\d{4}$")


if __name__ == "__main__":
    unittest.main()
