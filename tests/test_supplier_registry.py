import unittest
from supplier_validation import validate_supplier_code, validate_timezone
from schedule_utils import compute_next_run, next_after, validate_cron
from datetime import datetime, timezone, timedelta

class SupplierRegistryValidationTests(unittest.TestCase):
    def test_normalizes_supplier_code(self):
        self.assertEqual(validate_supplier_code(" OCS-2 "), "ocs-2")

    def test_rejects_invalid_supplier_code(self):
        for value in ("", "1ocs", "ocs space", "a"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_supplier_code(value)

    def test_accepts_iana_timezone(self):
        self.assertEqual(validate_timezone("Europe/Moscow"), "Europe/Moscow")

    def test_rejects_unknown_timezone(self):
        with self.assertRaises(ValueError):
            validate_timezone("Mars/Olympus")

    def test_interval_next_run_is_future_utc(self):
        now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        nxt = compute_next_run("INTERVAL", interval_minutes=30, timezone_name="Europe/Moscow", now=now)
        self.assertEqual(nxt, now + timedelta(minutes=30))

    def test_cron_next_run(self):
        now = datetime(2026, 12, 5, 10, 1, tzinfo=timezone.utc)
        nxt = compute_next_run("CRON", cron_expression="*/15 * * * *", timezone_name="UTC", now=now)
        self.assertEqual(nxt, datetime(2026, 12, 5, 10, 15, tzinfo=timezone.utc))

    def test_invalid_cron_rejected(self):
        with self.assertRaises(ValueError):
            validate_cron("not a cron", "UTC")

    def test_catch_up_skips_old_interval_slots(self):
        due = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 5, 10, 20, tzinfo=timezone.utc)
        nxt = next_after("INTERVAL", due, now, interval_minutes=30, timezone_name="UTC")
        self.assertEqual(nxt, datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc))

    def test_interval_catch_up_exact_boundary_advances_one_more_slot(self):
        due = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc)
        nxt = next_after("INTERVAL", due, now, interval_minutes=30, timezone_name="UTC")
        self.assertEqual(nxt, datetime(2026, 12, 5, 11, 0, tzinfo=timezone.utc))

    def test_interval_future_due_advances_from_due(self):
        due = datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc)
        now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        nxt = next_after("INTERVAL", due, now, interval_minutes=30, timezone_name="UTC")
        self.assertEqual(nxt, datetime(2026, 12, 5, 11, 0, tzinfo=timezone.utc))

if __name__ == "__main__":
    unittest.main()
