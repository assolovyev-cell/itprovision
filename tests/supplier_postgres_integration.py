"""MVP supplier acceptance against a pre-provisioned disposable PostgreSQL test DB.

Run: python -m unittest -v tests.supplier_postgres_integration
The repository integration guard verifies the configured role, DB and cluster ID.
This test does not provision a DB, apply migrations, or contact real sources.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest
from uuid import uuid4

from adapters.test_supplier import TestSupplierAdapter


class FixtureFeed:
    def __init__(self):
        self.supplier_code = "test_" + uuid4().hex
        self.ids = {"DEMO-001", "DEMO-002"}
        self.include_stock = True
        self.include_order = True
        self.observed_at = None

    def get_categories(self):
        return tuple(replace(c, supplier_code=self.supplier_code)
                     for c in TestSupplierAdapter().get_categories())

    def get_offers(self, category_ids, city):
        return tuple(replace(o, supplier_code=self.supplier_code,
                             product=replace(o.product, supplier_code=self.supplier_code),
                             stock=o.stock if self.include_stock else (),
                             prices=o.prices if self.include_order else o.prices[1:])
                     for o in TestSupplierAdapter().get_offers(category_ids, city)
                     if o.external_product_id in self.ids)


class SupplierPostgresIntegration(unittest.TestCase):
    def test_import_match_price_and_snapshot_replacement(self):
        from db import connect, require_test_target
        from importer import import_supplier
        from matching import run_matching, set_manual_match
        from pricing import _load_candidates

        require_test_target()
        with connect(purpose="integration"):
            pass
        first, second = FixtureFeed(), FixtureFeed()
        second.ids = {"DEMO-001"}
        now = lambda: datetime.now(timezone.utc)
        import_supplier(first, "City-A")
        import_supplier(first, "City-B")
        import_supplier(second, "City-A")
        run_matching()

        with connect() as conn:
            rows = conn.execute("""SELECT p.id,p.master_product_id,d.status FROM supplier_products p
              JOIN suppliers s ON s.id=p.supplier_id
              JOIN product_match_decisions d ON d.supplier_product_id=p.id
              WHERE s.code=ANY(%s) AND p.external_id='DEMO-001' ORDER BY p.id""",
              ([first.supplier_code, second.supplier_code],)).fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["status"], "auto_matched")
            master_id = rows[0]["master_product_id"]
            self.assertEqual(rows[1]["master_product_id"], master_id)
            _, metadata = _load_candidates(conn, master_id, now())
            self.assertTrue(any(row["vat_percent"] == Decimal("20") and c.currency == "RUB"
                                and c.stock_fresh and c.stock_quantity == 2 for row, c in metadata))
        set_manual_match(rows[1]["id"], master_id, actor="integration")
        run_matching(recheck_reviews=True)

        first.ids.remove("DEMO-002")
        first.include_stock, first.include_order = False, False
        import_supplier(first, "City-A")
        with connect() as conn:
            offers = conn.execute("""SELECT p.external_id,o.shipment_city,o.available_for_order,
                (SELECT count(*) FROM supplier_offer_prices x WHERE x.offer_id=o.id AND x.price_type='order' AND x.amount IS NOT NULL) AS prices,
                (SELECT count(*) FROM supplier_offer_stocks x WHERE x.offer_id=o.id AND x.quantity IS NOT NULL) AS stocks,
                (SELECT count(*) FROM supplier_stock_history x WHERE x.offer_id=o.id) AS history
              FROM supplier_offers o JOIN supplier_products p ON p.id=o.supplier_product_id
              JOIN suppliers s ON s.id=p.supplier_id WHERE s.code=%s""", (first.supplier_code,)).fetchall()
            by_key = {(o["external_id"], o["shipment_city"]): o for o in offers}
            a = by_key["DEMO-001", "City-A"]
            self.assertEqual((a["prices"], a["stocks"], a["history"]), (0, 0, 1))
            self.assertFalse(by_key["DEMO-002", "City-A"]["available_for_order"])
            self.assertTrue(by_key["DEMO-002", "City-B"]["available_for_order"])
            decision = conn.execute("SELECT status FROM product_match_decisions WHERE supplier_product_id=%s",
                                    (rows[1]["id"],)).fetchone()
            self.assertEqual(decision["status"], "manual")

        first.observed_at = now() - timedelta(days=2)
        with self.assertRaisesRegex(ValueError, "старше"):
            import_supplier(first, "City-A")
        first.observed_at = None
        first.ids.add("DEMO-002")
        first.include_order, first.include_stock = True, True
        import_supplier(first, "City-A")
        with connect() as conn:
            row = conn.execute("""SELECT o.available_for_order FROM supplier_offers o
              JOIN supplier_products p ON p.id=o.supplier_product_id
              JOIN suppliers s ON s.id=p.supplier_id WHERE s.code=%s AND p.external_id='DEMO-002'
              AND o.shipment_city='City-A'""", (first.supplier_code,)).fetchone()
            self.assertTrue(row["available_for_order"])
