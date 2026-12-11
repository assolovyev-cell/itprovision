from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest
from unittest.mock import Mock, patch

from availability import normalize_availability, validate_profile
from creatium_connector import _eligible_offers, _public_quantity


class AvailabilityTests(unittest.TestCase):
    def test_numeric_and_bounds(self):
        for raw, kind, expected, status in (
            ("0", "exact", Decimal(0), "absent"),
            ("12", "exact", Decimal(12), "available"),
            (">=5", "lower_bound", Decimal(5), "available"),
            ("≥5", "lower_bound", Decimal(5), "available"),
            ("-1", "unknown", None, "unknown"),
            (">>=5", "unknown", None, "unknown"),
        ):
            with self.subTest(raw=raw):
                stock = normalize_availability(raw, "3logic", "availability")
                self.assertEqual((stock.raw, stock.quantity_kind, stock.quantity, stock.status),
                                 (raw, kind, expected, status))

    def test_supplier_and_column_dictionaries(self):
        levels = ["minimal", "limited", "sufficient", "many"]
        config = {"version": "confirmed-2", "columns": {"availability": {
            "+" * i: ["available", level] for i, level in enumerate(levels, 1)
        }}}
        config["columns"]["availability"][""] = ["absent", None]
        validate_profile("3logic", config)
        for i, level in enumerate(levels, 1):
            raw = "+" * i
            stock = normalize_availability(raw, "3logic", "availability", config)
            self.assertEqual((stock.quantity, stock.quantity_kind, stock.level, stock.profile_version),
                             (None, "qualitative", level, "confirmed-2"))
            self.assertEqual(normalize_availability(raw, "3logic", "availability").status, "unknown")
        self.assertEqual(normalize_availability("", "3logic", "availability", config).status, "absent")
        self.assertEqual(normalize_availability(None, "3logic", "availability", config).status, "unknown")
        self.assertEqual(normalize_availability("", "servers_stock", "stock").status, "unknown")
        self.assertEqual(normalize_availability("-", "3logic", "availability").status, "absent")
        for marker in ("*", "**", "***"):
            self.assertEqual(normalize_availability(marker, "servers_stock", "transit").status, "transit")
        self.assertEqual(normalize_availability("**", "servers_stock", "stock").status, "available")
        self.assertEqual(normalize_availability("*", "servers_stock", "stock").status, "unknown")
        self.assertEqual(normalize_availability("Резерв", "3logic", "availability").status, "reserved")

    def test_transit_column_cannot_be_configured_as_available(self):
        config = {"version": "v2", "columns": {"transit": {"*": ["available", None]}}}
        with self.assertRaises(ValueError):
            validate_profile("servers_stock", config)

    def test_publisher_requires_compatibility_and_fresh_observation(self):
        now = datetime.now(timezone.utc)
        record = {"master_product_id": 1, "stock_quantity": None, "stock_qualitative": True,
                  "stock_observed_at": now, "stock_latest_at": now, "available_for_order": True}
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = [record]
        with patch.dict("os.environ", {"ITPROVISION_PUBLISH_QUALITATIVE_STOCK": "0"}):
            self.assertEqual(_eligible_offers(conn, 1, now), [])
        with patch.dict("os.environ", {"ITPROVISION_PUBLISH_QUALITATIVE_STOCK": "1"}):
            row, = _eligible_offers(conn, 1, now)
            self.assertIsNone(_public_quantity(row))
            self.assertEqual(_eligible_offers(conn, 1, now + timedelta(days=1)), [])
            record["available_for_order"] = False
            self.assertEqual(_eligible_offers(conn, 1, now), [])
