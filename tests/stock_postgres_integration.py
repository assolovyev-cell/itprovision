"""Availability acceptance using the pre-provisioned disposable CI cluster."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import unittest
from unittest.mock import patch

from availability import normalize_availability
from supplier_contract import SupplierStock
from tests.supplier_postgres_integration import FixtureFeed


class QualityFeed(FixtureFeed):
    def __init__(self):
        super().__init__()
        self.ids = {"DEMO-001"}
        self.quantitative = False
        self.minimum = 1

    def get_offers(self, category_ids, city):
        signal = normalize_availability("**", "servers_stock", "stock")
        quality = SupplierStock("Q", "warehouse", None, None, can_reserve=True, availability=signal)
        transit_signal = normalize_availability("9", "servers_stock", "transit")
        transit = SupplierStock("T", "transit", None, Decimal(9), can_reserve=False, availability=transit_signal)
        for offer in super().get_offers(category_ids, city):
            product = replace(offer.product, mpn="STOCK-SYNTHETIC-01", brand="Synthetic-Stock",
                              name="Stock Fixture", localized_name="Qualitative Inventory Fixture",
                              product_name="Stock Fixture")
            yield replace(offer, product=product, stock=(quality, transit, *(offer.stock if self.quantitative else ())),
                          min_order_quantity=Decimal(self.minimum))


class StockPostgresIntegration(unittest.TestCase):
    def test_nullable_quality_mixed_stock_moq_and_recovery(self):
        from creatium_connector import _eligible_offers, _public_quantity, build_response
        from db import connect, require_test_target
        from importer import import_supplier
        from matching import run_matching
        from pricing import _load_candidates

        require_test_target()
        feed = QualityFeed()
        city = "Stock-Acceptance"
        import_supplier(feed, city)
        run_matching()
        with connect(purpose="integration") as conn:
            product = conn.execute("""SELECT p.master_product_id, p.source_payload FROM supplier_products p
              JOIN suppliers s ON s.id=p.supplier_id WHERE s.code=%s""", (feed.supplier_code,)).fetchone()
        master = product["master_product_id"]
        self.assertIsNotNone(master, "The dedicated stock fixture must get its own master product")
        saved = product["source_payload"]["availability_v1"][city]["Q"]
        self.assertEqual((saved["raw"], saved["quantity_kind"]), ("**", "qualitative"))
        with connect() as conn:
            category = conn.execute("""INSERT INTO master_categories(code,name,publish_enabled)
              VALUES ('stock-ci','Stock CI',TRUE) RETURNING id""").fetchone()["id"]
            conn.execute("INSERT INTO master_product_categories(master_product_id,category_id) VALUES (%s,%s)",
                         (master, category))
            conn.execute("UPDATE publisher_settings SET enabled=TRUE WHERE id=1")
        with patch.dict("os.environ", {"ITPROVISION_PUBLISH_QUALITATIVE_STOCK": "0"}), connect() as conn:
            self.assertEqual(build_response(conn, "products", {"properties": {"master_product_id": str(master)}})
                             ["rows"], [])
        with patch.dict("os.environ", {"ITPROVISION_PUBLISH_QUALITATIVE_STOCK": "1"}):
            with connect() as conn:
                now = datetime.now(timezone.utc)
                row, = _eligible_offers(conn, master, now)
                self.assertIsNone(_public_quantity(row))
                payload = build_response(conn, "products", {"properties": {"master_product_id": str(master)}})
                published, = json.loads(json.dumps(payload))["rows"]
                self.assertIsNone(published["qty"])
                self.assertEqual(published["in_stock"], "В наличии")
                self.assertEqual(published["price_status"], "request")
                self.assertNotIn("source_payload", published)
                candidate, = _load_candidates(conn, master, now)[0]
                self.assertIsNone(candidate.stock_quantity)
                self.assertTrue(candidate.qualitative_stock)
                self.assertEqual(_eligible_offers(conn, master, now + timedelta(days=2)), [])
            feed.quantitative = True
            import_supplier(feed, city)
            with connect() as conn:
                row, = _eligible_offers(conn, master, datetime.now(timezone.utc))
                self.assertEqual(_public_quantity(row), 2)
            feed.minimum = 2
            import_supplier(feed, city)
            with connect() as conn:
                self.assertEqual(_eligible_offers(conn, master, datetime.now(timezone.utc)), [])
            feed.minimum = 1
            feed.ids.clear()
            import_supplier(feed, city)
            with connect() as conn:
                self.assertEqual(_eligible_offers(conn, master, datetime.now(timezone.utc)), [])
            feed.ids.add("DEMO-001")
            import_supplier(feed, city)
            with connect() as conn:
                self.assertEqual(len(_eligible_offers(conn, master, datetime.now(timezone.utc))), 1)
