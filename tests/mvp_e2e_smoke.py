"""Сквозной HTTP smoke на подготовленной одноразовой PostgreSQL 16."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from unittest.mock import patch
from uuid import uuid4
import unittest

from tests.finance_postgres_integration import DomesticFinanceFeed


class SmokeFeed(DomesticFinanceFeed):
    def __init__(self, identity, currency):
        super().__init__()
        self.identity = identity
        self.currency = currency

    def get_offers(self, category_ids, city):
        for offer in super().get_offers(category_ids, city):
            yield replace(offer, product=replace(offer.product,
                mpn=self.identity, name=self.identity, localized_name=self.identity,
                brand=self.identity))


class MVPSmoke(unittest.TestCase):
    def test_rub_then_stale_fx_isolation(self):
        from db import connect, require_test_target
        require_test_target()
        from api import (app, CategoryCreate, ProductCategoriesPut, PublisherSettingsPut,
                         create_master_category, assign_product_categories, put_publisher_settings,
                         add_company_tax_profile, add_supplier_tax_profile)
        from finance_profiles import CompanyProfile, SupplierProfile
        from importer import import_supplier
        from matching import run_matching
        from pricing import run_pricing
        from currency_rates import CBR_CACHE_SOURCE, MOSCOW
        from fastapi.testclient import TestClient

        admin = {"username": "ci-smoke"}
        prefix = "smoke-" + uuid4().hex
        now = datetime.now(timezone.utc)
        starting = now - timedelta(seconds=1)
        rub = SmokeFeed(prefix + "-rub", "RUB")
        fx = SmokeFeed(prefix + "-fx", "USD")
        with connect() as conn:
            add_company_tax_profile(CompanyProfile(version=prefix, valid_from=starting,
                treatment={"output_vat_rate":"0.22","profit_tax_rate":"0.25"}), admin, conn)
            category = create_master_category(CategoryCreate(code=prefix, name=prefix,
                publish_enabled=True), admin, conn)["id"]
            put_publisher_settings(PublisherSettingsPut(enabled=True, currency="RUB"), admin, conn)

        def ingest(feed):
            import_supplier(feed, "Smoke City")
            run_matching()
            with connect() as conn:
                row = conn.execute("""SELECT p.master_product_id, s.id supplier_id
                    FROM supplier_products p JOIN suppliers s ON s.id=p.supplier_id
                    WHERE s.code=%s""", (feed.supplier_code,)).fetchone()
                self.assertIsNotNone(row)
                master = row["master_product_id"]
                self.assertIsNotNone(master)
                assign_product_categories(master, ProductCategoriesPut(category_ids=[category]), admin, conn)
                conn.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,
                    min_margin_percent,rounding_step) VALUES (%s,'product',%s,0,0,0.01)""",
                    (feed.identity, str(master)))
                add_supplier_tax_profile(row["supplier_id"], SupplierProfile(version=prefix, valid_from=starting,
                    treatment={"input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                               "deduction_evidence":"SYNTHETIC-CI-ONLY"}), admin, conn)
            return master

        def public(client, master):
            response = client.post("/creatium/connector/products",
                headers={"X-ITProvision-Token":"synthetic-smoke-only"},
                json={"properties":{"master_product_id":str(master)}})
            self.assertEqual(response.status_code, 200, response.text)
            rows = response.json()["rows"]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["master_product_id"], str(master))
            self.assertEqual(row["currency"], "RUB")
            self.assertGreater(row["qty"], 0)
            for key in ("supplier_id","supplier_code","procurement_price","margin","explanation","fx_reference"):
                self.assertNotIn(key, row)
            self.assertNotIn(rub.supplier_code, response.text)
            self.assertNotIn(fx.supplier_code, response.text)
            return row

        with patch.dict("os.environ", {"CREATIUM_CONNECTOR_TOKEN":"synthetic-smoke-only",
                                       "CREATIUM_CONNECTOR_HMAC_SECRET":""}):
            with TestClient(app) as client:
                rub_id = ingest(rub)
                self.assertEqual(run_pricing(master_product_ids=[rub_id])["calculated"], 1)
                row = public(client, rub_id)
                self.assertEqual(row["price_status"], "active")
                self.assertEqual(D(str(row["price"])), D("100000.00"))

                fx_id = ingest(fx)
                self.assertNotEqual(rub_id, fx_id)
                with connect() as conn:
                    # Изолированная устаревшая запись, не допуск реального источника.
                    conn.execute("""INSERT INTO currency_rates(currency,rate,source,as_of)
                        VALUES ('USD',92.12345,%s,%s)""",
                        (CBR_CACHE_SOURCE, now.astimezone(MOSCOW).date()-timedelta(days=7)))
                self.assertEqual(run_pricing(master_product_ids=[fx_id])["needs_update"], 1)
                with connect() as conn:
                    last = conn.execute("""SELECT status,explanation FROM pricing_calculations
                        WHERE master_product_id=%s ORDER BY id DESC LIMIT 1""", (fx_id,)).fetchone()
                    self.assertEqual(last["status"], "needs_update")
                    rejected, = last["explanation"]["offers"]
                    self.assertIn("fx_reference_missing_or_stale", rejected["blocks"])
                    self.assertEqual(rejected["original_price"]["currency"], "USD")
                blocked = public(client, fx_id)
                self.assertIsNone(blocked["price"])
                self.assertNotEqual(blocked["price_status"], "active")
                after = public(client, rub_id)
                self.assertEqual(after["price_status"], "active")
                self.assertEqual(D(str(after["price"])), D("100000.00"))
