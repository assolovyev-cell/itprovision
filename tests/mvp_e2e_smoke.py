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


class PublisherAlternativeSmoke(unittest.TestCase):
    def scenario(self, *, rub=True, fx=True, same_supplier=False, profile=True, http_only=False):
        from api import (app, CategoryCreate, ProductCategoriesPut, PublisherSettingsPut,
                         create_master_category, assign_product_categories, put_publisher_settings,
                         add_company_tax_profile, add_supplier_tax_profile)
        from currency_rates import CBR_CACHE_SOURCE, MOSCOW
        from db import connect, require_test_target
        from finance_profiles import CompanyProfile, SupplierProfile
        from importer import import_supplier
        from matching import run_matching
        from fastapi.testclient import TestClient

        require_test_target()
        self.connect = connect
        self.admin = {"username": "ci-alternative"}
        tag = "alt-" + uuid4().hex
        now = datetime.now(timezone.utc)
        starting = now - timedelta(seconds=1)
        self.rub = SmokeFeed(tag, "RUB")
        self.fx = SmokeFeed(tag, "USD")
        if same_supplier:
            self.fx.supplier_code = self.rub.supplier_code
        if rub:
            import_supplier(self.rub, "RUB City")
        if fx:
            import_supplier(self.fx, "FX City")
        run_matching()
        with connect() as conn:
            put_publisher_settings(PublisherSettingsPut(enabled=True, currency="RUB"), self.admin, conn)
            self.category = create_master_category(CategoryCreate(code=tag, name=tag, publish_enabled=True),
                                                   self.admin, conn)["id"]
            add_company_tax_profile(CompanyProfile(version=tag, valid_from=starting,
                treatment={"output_vat_rate":"0.22","profit_tax_rate":"0.25"}), self.admin, conn)
            if fx:
                conn.execute("""INSERT INTO currency_rates(currency,rate,source,as_of)
                    VALUES ('USD',92.12345,%s,%s) ON CONFLICT DO NOTHING""",
                    (CBR_CACHE_SOURCE, now.astimezone(MOSCOW).date()-timedelta(days=7)))
            rows = conn.execute("""SELECT sp.master_product_id,sp.supplier_id,s.code,o.shipment_city,o.id
                FROM supplier_products sp JOIN suppliers s ON s.id=sp.supplier_id
                JOIN supplier_offers o ON o.supplier_product_id=sp.id WHERE s.code=ANY(%s)""",
                ([self.rub.supplier_code, self.fx.supplier_code],)).fetchall()
            self.assertEqual(len(rows), int(rub)+int(fx))
            masters = {row["master_product_id"] for row in rows}
            self.assertEqual(len(masters), 1)
            self.master = masters.pop()
            self.assertIsNotNone(self.master)
            self.by_city = {row["shipment_city"]: row for row in rows}
            assign_product_categories(self.master, ProductCategoriesPut(category_ids=[self.category]), self.admin, conn)
            rule = conn.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,
                min_margin_percent,rounding_step) VALUES (%s,'product',%s,0,0,0.01) RETURNING id""",
                (tag, str(self.master))).fetchone()
            self.rule = rule["id"]
            suppliers = {row["supplier_id"] for row in rows if profile or row["code"] != self.rub.supplier_code}
            for supplier in suppliers:
                add_supplier_tax_profile(supplier, SupplierProfile(version=tag, valid_from=starting,
                    treatment={"input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                               "deduction_evidence":"SYNTHETIC-CI-ONLY"}), self.admin, conn)
        self.enterContext(patch.dict("os.environ", {"CREATIUM_CONNECTOR_TOKEN":"synthetic-alternative-only",
                                                   "CREATIUM_CONNECTOR_HMAC_SECRET":""}))
        client = TestClient(app)
        if http_only:
            # Прямые HTTP-запросы к ASGI без запуска lifecycle в тесте кандидата.
            self.client = client
            self.addCleanup(client.close)
        else:
            self.client = self.enterContext(client)

    def change(self, statement, params):
        with self.connect() as conn:
            self.assertGreater(conn.execute(statement, params).rowcount, 0)

    def calculate(self, *, inspect_fx=False):
        from pricing import run_pricing
        result = run_pricing(master_product_ids=[self.master])
        if inspect_fx:
            with self.connect() as conn:
                report = conn.execute("""SELECT explanation FROM pricing_calculations WHERE master_product_id=%s
                     ORDER BY id DESC LIMIT 1""", (self.master,)).fetchone()["explanation"]
            foreign, = [r for r in report["offers"] if r["original_price"]["currency"] == "USD"]
            self.assertIn("fx_reference_missing_or_stale", foreign["blocks"])
            self.assertIn("fx_market_policy_not_confirmed", foreign["blocks"])
        return result

    def public(self, expected):
        result = self.client.post("/creatium/connector/products",
            headers={"X-ITProvision-Token":"synthetic-alternative-only"},
            json={"properties":{"master_product_id":str(self.master)}})
        self.assertEqual(result.status_code, 200, result.text)
        rows = result.json()["rows"]
        if expected == "hidden":
            self.assertEqual(rows, [])
            return
        row, = rows
        self.assertEqual(row["master_product_id"], str(self.master))
        self.assertEqual(set(row), {"sku", "master_product_id", "title", "brand", "mpn", "price",
            "price_status", "price_label", "currency", "qty", "in_stock", "category_ids", "image",
            "specs", "created_at", "updated_at"})
        for feed in (self.rub, self.fx):
            self.assertNotIn(feed.supplier_code, result.text)
        self.assertEqual(row["currency"], "RUB")
        if expected == "request":
            self.assertIsNone(row["price"])
            self.assertEqual(row["price_status"], "request")
        else:
            self.assertEqual(D(str(row["price"])), D("100000.00"))
            self.assertEqual(row["price_status"], "active")

    def test_t01_rub_only(self):
        self.scenario(fx=False)
        self.calculate()
        self.public("active")

    def test_t02_stale_usd_only(self):
        self.scenario(rub=False)
        self.calculate(inspect_fx=True)
        self.public("request")

    def test_t03_independent_same_master(self):
        self.scenario()
        self.assertNotEqual(self.by_city["RUB City"]["supplier_id"], self.by_city["FX City"]["supplier_id"])
        self.assertEqual(self.calculate(inspect_fx=True)["calculated"], 1)
        self.public("active")

    def test_t04_rub_rank_zero(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE suppliers SET reliability_score=0 WHERE id=%s", (self.by_city["RUB City"]["supplier_id"],))
        self.public("request")

    def test_t05_stale_rub_price(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE supplier_offer_prices SET observed_at=now()-interval '30 days' WHERE offer_id=%s",
                    (self.by_city["RUB City"]["id"],))
        self.public("request")

    def test_t06_stale_rub_stock(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE supplier_offer_stocks SET observed_at=now()-interval '30 days' WHERE offer_id=%s",
                    (self.by_city["RUB City"]["id"],))
        self.public("request")

    def test_t07_commercial_max_below_cost(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE pricing_rules SET max_price=99999.99 WHERE id=%s", (self.rule,))
        self.public("request")

    def test_t08_missing_rub_tax_profile(self):
        self.scenario(profile=False)
        self.assertEqual(self.calculate()["needs_update"], 1)
        self.public("request")

    def test_t09_stale_calculation_snapshot(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE supplier_offer_prices SET amount=100001 WHERE offer_id=%s",
                    (self.by_city["RUB City"]["id"],))
        self.public("request")

    def test_t10_disabled_category(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE master_categories SET publish_enabled=FALSE WHERE id=%s", (self.category,))
        self.public("hidden")

    def test_t11_blocked_usd_higher_priority(self):
        self.scenario()
        self.change("UPDATE suppliers SET priority=1 WHERE id=%s", (self.by_city["FX City"]["supplier_id"],))
        self.change("UPDATE suppliers SET priority=100 WHERE id=%s", (self.by_city["RUB City"]["supplier_id"],))
        self.calculate(inspect_fx=True)
        self.public("active")

    def test_t12_manual_price_preview_cannot_bypass(self):
        from api import FinancialPreview, finance_preview

        self.scenario()
        self.calculate()
        with self.connect() as conn:
            result = finance_preview(self.master, FinancialPreview(manual_price="99999.99"), self.admin, conn)
        self.assertEqual(result["status"], "blocked")
        self.assertIsNone(result["price"])
        blocked = {reason for offer in result["offers"] for reason in offer["blocks"]}
        self.assertIn("unsafe_manual_price", blocked)
        self.assertIn("fx_market_policy_not_confirmed", blocked)
        self.public("active")

    def test_t13_recalculation_reproducible(self):
        self.scenario()
        for _ in range(2):
            self.calculate(inspect_fx=True)
            self.public("active")

    def test_t14_public_contract_allowlist(self):
        self.scenario()
        self.calculate()
        self.public("active")

    def test_t15_global_publisher_switch(self):
        self.scenario()
        self.calculate()
        self.change("UPDATE publisher_settings SET enabled=FALSE WHERE id=%s", (1,))
        self.public("hidden")

    def test_t16_shared_supplier_not_independent(self):
        self.scenario(same_supplier=True)
        self.assertEqual(self.by_city["RUB City"]["supplier_id"], self.by_city["FX City"]["supplier_id"])
        self.calculate()
        self.public("request")
