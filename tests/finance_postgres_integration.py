"""Finance acceptance against the pinned disposable CI candidate."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import unittest

from tests.supplier_postgres_integration import FixtureFeed


class DomesticFinanceFeed(FixtureFeed):
    adapter_code = "ocs"
    currency = "RUB"

    def __init__(self):
        super().__init__()
        self.ids = {"DEMO-001"}

    def get_offers(self, category_ids, city):
        for offer in super().get_offers(category_ids, city):
            product = replace(offer.product, mpn="FINANCE-CI-01", brand="Finance Fixture", vat_percent=None,
                              name="Finance Cost Fixture", localized_name="Finance Cost Fixture")
            yield replace(offer, product=product, prices=(replace(offer.prices[0], amount=D("100000"), currency=self.currency),))


class FinancePostgresIntegration(unittest.TestCase):
    def test_profile_history_pricing_publisher_and_manual_floor(self):
        from api import FinancialPreview, add_company_tax_profile, add_supplier_tax_profile, finance_preview
        from currency_rates import CBR_CACHE_SOURCE, MOSCOW
        from creatium_connector import _eligible_offers, _select_offer
        from db import connect, require_test_target
        from finance_profiles import CompanyProfile, SupplierProfile, get_profile_history
        from importer import import_supplier
        from matching import run_matching
        from pricing import run_pricing

        require_test_target()
        admin = {"username": "ci-finance"}
        now = lambda: datetime.now(timezone.utc)
        starting = now() - timedelta(days=1)
        feed = DomesticFinanceFeed()
        import_supplier(feed, "Finance City")
        run_matching()
        with connect() as conn:
            product = conn.execute("""SELECT p.master_product_id, s.id supplier_id FROM supplier_products p
              JOIN suppliers s ON s.id=p.supplier_id WHERE s.code=%s""", (feed.supplier_code,)).fetchone()
            master, supplier_id = product["master_product_id"], product["supplier_id"]
            self.assertIsNotNone(master)
            conn.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,
               min_margin_percent,rounding_step) VALUES ('finance fixture','product',%s,0,0,0.01)""", (str(master),))
            add_company_tax_profile(CompanyProfile(version="osno", valid_from=starting,
                treatment={"output_vat_rate":"0.22","profit_tax_rate":"0.25"}), admin, conn)
        self.assertEqual(run_pricing(master_product_ids=[master])["needs_update"], 1)
        with connect() as conn:
            add_supplier_tax_profile(supplier_id, SupplierProfile(version="vat5", valid_from=starting,
                treatment={"input_vat_rate":"0.05","price_includes_vat":True,"input_vat_recoverable":True,
                           "deduction_evidence":"SYNTHETIC-CI-ONLY"}), admin, conn)
            denied = finance_preview(master, FinancialPreview(manual_price="116190.47"), admin, conn)
            self.assertEqual(denied["status"], "blocked")
        self.assertEqual(run_pricing(master_product_ids=[master])["calculated"], 1)
        with connect() as conn:
            t = now()
            selected = _select_offer(conn, master, _eligible_offers(conn, master, t), "RUB", t)
            self.assertEqual(selected["retail_price"], D("116190.48"))
            add_supplier_tax_profile(supplier_id, SupplierProfile(version="vat22", valid_from=t,
                treatment={"input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                           "deduction_evidence":"SYNTHETIC-CI-ONLY"}), admin, conn)
        import_supplier(feed, "Finance City")
        with connect() as conn:
            self.assertEqual(len(get_profile_history(conn, f"supplier:{supplier_id}")), 2)
            t = now()
            self.assertIsNone(_select_offer(conn, master, _eligible_offers(conn, master, t), "RUB", t)["retail_price"])
        self.assertEqual(run_pricing(master_product_ids=[master])["calculated"], 1)
        with connect() as conn:
            t = now()
            self.assertEqual(_select_offer(conn, master, _eligible_offers(conn, master, t), "RUB", t)["retail_price"],
                             D("100000.00"))

        # A fresh verified daily reference does not remove a missing market gate.
        with connect() as conn:
            conn.execute("""INSERT INTO currency_rates(currency,rate,source,as_of)
                VALUES ('USD',92.12345,%s,%s)""", (CBR_CACHE_SOURCE, now().astimezone(MOSCOW).date()))
        feed.currency = "USD"
        import_supplier(feed, "Finance City")
        self.assertEqual(run_pricing(master_product_ids=[master])["needs_update"], 1)
        with connect() as conn:
            last = conn.execute("""SELECT status,explanation FROM pricing_calculations
              WHERE master_product_id=%s ORDER BY id DESC LIMIT 1""", (master,)).fetchone()
            self.assertEqual(last["status"], "needs_update")
            rejected, = last["explanation"]["offers"]
            self.assertIn("fx_market_policy_not_confirmed", rejected["blocks"])
            self.assertEqual(rejected["fx_reference"]["calculation_rate"], "92.1234")
            self.assertEqual(rejected["original_price"]["currency"], "USD")
            t = now()
            self.assertIsNone(_select_offer(conn, master, _eligible_offers(conn, master, t), "RUB", t)["retail_price"])

        # A disqualified supplier cannot provide stock or a price. A different,
        # matched direct-RUB offer still needs complete independent proof.
        alternative = DomesticFinanceFeed()
        import_supplier(alternative, "Finance City")
        run_matching()
        with connect() as conn:
            conn.execute("UPDATE suppliers SET reliability_score=0 WHERE id=%s", (supplier_id,))
            alt = conn.execute("""SELECT p.master_product_id, s.id supplier_id FROM supplier_products p
              JOIN suppliers s ON s.id=p.supplier_id WHERE s.code=%s""", (alternative.supplier_code,)).fetchone()
            self.assertEqual(alt["master_product_id"], master)
            add_supplier_tax_profile(alt["supplier_id"], SupplierProfile(version="rub-alt", valid_from=starting,
                treatment={"input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                           "deduction_evidence":"SYNTHETIC-CI-ONLY"}), admin, conn)
        self.assertEqual(run_pricing(master_product_ids=[master])["calculated"], 1)
        with connect() as conn:
            t = now()
            rows = _eligible_offers(conn, master, t)
            self.assertEqual([row["supplier_id"] for row in rows], [alt["supplier_id"]])
            self.assertEqual(_select_offer(conn, master, rows, "RUB", t)["retail_price"], D("100000.00"))
