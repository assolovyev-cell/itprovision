"""Proposed SEC-01 contract tests for ITProvision 0.7.1-dev.

These tests are intentionally kept OUTSIDE the Backend archive.
They describe the required post-fix public projection contract and are
expected to fail against the unmodified audit3 implementation.

Run after implementation by placing the Backend root on PYTHONPATH:
    PYTHONPATH=/path/to/ITProvision_0.7.1-dev \
      python -m unittest discover -s proposed_tests -p "test_*.py" -v
"""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

import creatium_connector as cc

APPROVED_PROPERTIES = [
    {"name": "CPU Model", "value": "Intel Xeon Gold 6430"},
    {"name": "RAM Capacity", "value": "512 GB"},
]
FORBIDDEN_PROPERTIES = [
    {"name": "supplier_name", "value": "OCS INTERNAL"},
    {"name": "supplier_code", "value": "ocs"},
    {"name": "supplier_id", "value": "77"},
    {"name": "supplier_product_id", "value": "991122"},
    {"name": "offer_id", "value": "881122"},
    {"name": "purchase_price", "value": "100.00"},
    {"name": "procurement_price", "value": "95.00"},
    {"name": "margin", "value": "17%"},
    {"name": "supplier_internal_cost", "value": "secret-cost-marker"},
    {"name": "api_token", "value": "SECURITY_TEST_TOKEN_DO_NOT_PUBLISH"},
    {"name": "internal_note", "value": "internal-only-marker"},
    {"name": "source_url", "value": "https://internal.example.local/item/1"},
    {"name": "private_custom_field", "value": "private-value-marker"},
]
EXPECTED_PUBLIC = [
    ("Модель процессора", "Intel Xeon Gold 6430"),
    ("Объём оперативной памяти", "512 GB"),
]

class FakeResult:
    def __init__(self, rows=None, one=None):
        self.rows = rows or []
        self.one = one
    def fetchall(self):
        return self.rows
    def fetchone(self):
        return self.one

class PropertyRowsConn:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return FakeResult(rows=self.rows)

class ProductRowsConn:
    def __init__(self, properties):
        self.properties = properties
    def execute(self, sql, params=None):
        if "to_regnamespace('fx')" in sql:
            return FakeResult(one={"present": False})
        if "SELECT enabled,currency FROM publisher_settings" in sql:
            return FakeResult(one={"enabled": True, "currency": "RUB"})
        if "WITH product_category_map AS" in sql:
            return FakeResult(rows=[{
                "id": 5, "mpn": "SRV-6430", "brand": "ExampleBrand",
                "canonical_name": "Rack Server",
                "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc),
                "updated_at": datetime(2026, 12, 7, tzinfo=timezone.utc),
                "category_ids": [10], "category_names": ["Серверы"], "image": "",
            }])
        if "SELECT pp.master_product_id,pp.selected_offer_id,pp.retail_price" in sql:
            return FakeResult(rows=[{
                "master_product_id": 5, "selected_offer_id": 50,
                "retail_price": "250000.00",
            }])
        if "SELECT DISTINCT ON (sp.master_product_id)" in sql:
            return FakeResult(rows=[{
                "master_product_id": 5, "properties": self.properties,
            }])
        raise AssertionError("Unexpected SQL: " + sql[:160])

class PublicPropertySecurityContractTests(unittest.TestCase):
    def _content_row(self, row_id, properties, updated_at=None):
        return {
            # `id` is master_products.id in the current query.
            "id": 5, "content_id": row_id, "mpn": "SRV-6430",
            "properties": properties,
            "updated_at": updated_at or datetime(2026, 12, 7, tzinfo=timezone.utc),
        }

    def test_only_allowlisted_properties_are_in_property_dataset(self):
        conn = PropertyRowsConn([
            self._content_row(11, APPROVED_PROPERTIES + FORBIDDEN_PROPERTIES)
        ])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        actual = [(r["name"], r["value"]) for r in rows]
        self.assertEqual(actual, EXPECTED_PUBLIC)

    def test_unknown_attribute_is_denied_by_default(self):
        conn = PropertyRowsConn([self._content_row(11, [
            {"name": "Private Custom Field", "value": "private-value-marker"},
            {"name": "Internal Debug", "value": "debug-marker"},
        ])])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        self.assertEqual(rows, [])

    def test_supplier_identity_and_commercial_fields_never_escape(self):
        conn = PropertyRowsConn([
            self._content_row(11, APPROVED_PROPERTIES + FORBIDDEN_PROPERTIES)
        ])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        serialized = repr(rows)
        for marker in (
            "OCS INTERNAL", "supplier_internal_cost", "secret-cost-marker",
            "SECURITY_TEST_TOKEN_DO_NOT_PUBLISH", "internal-only-marker",
            "procurement_price", "margin", "private-value-marker",
        ):
            self.assertNotIn(marker, serialized)

    def test_aliases_emit_canonical_public_names_not_supplier_names(self):
        conn = PropertyRowsConn([self._content_row(11, [
            {"name": "CPU Model", "value": "Intel Xeon Gold 6430"},
            {"name": "Модель процессора", "value": "Intel Xeon Gold 6430"},
            {"name": "RAM Capacity", "value": "512 GB"},
        ])])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        names = [r["name"] for r in rows]
        self.assertEqual(names.count("Модель процессора"), 1)
        self.assertNotIn("CPU Model", names)
        self.assertEqual(names.count("Объём оперативной памяти"), 1)

    def test_only_latest_content_record_is_used(self):
        older = self._content_row(10, [
            {"name": "CPU Model", "value": "Old CPU"},
            {"name": "Storage Capacity", "value": "128 GB"},
        ], datetime(2026, 12, 6, tzinfo=timezone.utc))
        newer = self._content_row(12, [
            {"name": "CPU Model", "value": "New CPU"},
            {"name": "RAM Capacity", "value": "512 GB"},
        ], datetime(2026, 12, 7, tzinfo=timezone.utc))
        conn = PropertyRowsConn([newer, older])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        values = [r["value"] for r in rows]
        self.assertIn("New CPU", values)
        self.assertNotIn("Old CPU", values)
        self.assertNotIn("128 GB", values)

    def test_conflicting_alias_values_fail_closed(self):
        conn = PropertyRowsConn([self._content_row(11, [
            {"name": "CPU Model", "value": "Intel Xeon"},
            {"name": "Модель процессора", "value": "AMD EPYC"},
        ])])
        rows = cc._property_rows(conn, [{"master_product_id": "5"}])
        self.assertFalse(any(r["name"] == "Модель процессора" for r in rows))

    def test_specs_and_property_dataset_use_identical_projection(self):
        props = APPROVED_PROPERTIES + FORBIDDEN_PROPERTIES
        conn = ProductRowsConn(props)
        selected_offer = {
            "offer_id": 50, "supplier_id": 7,
            "supplier_code": "internal-supplier-code",
            "stock_quantity": 3, "retail_price": None, "price_status": "active",
        }
        with patch.object(cc, "_eligible_offers_bulk", return_value={5: [{}]}), \
             patch.object(cc, "_select_offer", return_value=selected_offer):
            product_rows = cc._product_rows(conn)

        property_conn = PropertyRowsConn([self._content_row(11, props)])
        property_rows = cc._property_rows(property_conn, [{"master_product_id": "5"}])
        specs = product_rows[0]["specs"]
        for name, value in EXPECTED_PUBLIC:
            self.assertIn(name, specs)
            self.assertIn(value, specs)
        for marker in (
            "OCS INTERNAL", "supplier_internal_cost", "secret-cost-marker",
            "SECURITY_TEST_TOKEN_DO_NOT_PUBLISH", "internal-only-marker",
            "procurement_price", "private-value-marker",
        ):
            self.assertNotIn(marker, specs)
        specs_pairs = {
            tuple(line.removeprefix("- **").split("**: ", 1))
            for line in specs.splitlines() if line.startswith("- **")
        }
        property_pairs = {(r["name"], r["value"]) for r in property_rows}
        self.assertEqual(specs_pairs, property_pairs)

    def test_unpublished_products_have_no_property_rows(self):
        conn = PropertyRowsConn([self._content_row(11, APPROVED_PROPERTIES)])
        self.assertEqual(cc._property_rows(conn, []), [])
        self.assertEqual(conn.calls, [])

    def test_properties_dataset_contains_no_supplier_columns(self):
        self.assertEqual(
            [c["id"] for c in cc.PROPERTY_COLUMNS],
            ["product_sku", "name", "value"],
        )
        forbidden = {
            "supplier_name", "supplier_code", "supplier_id",
            "supplier_product_id", "offer_id", "procurement_price",
            "purchase_price", "margin", "api_token",
        }
        self.assertTrue(forbidden.isdisjoint({c["id"] for c in cc.PROPERTY_COLUMNS}))


class ValueValidationTests(unittest.TestCase):
    def test_bad_values_and_markup(self):
        from public_properties import project_properties
        for value in (None, '', [], {}, True, float('nan'), 'x'*121, '<script>', '[x](url)', 'https://x.ru', 'www.x.ru', 'a@b.ru', '\nXeon', 'SECURITY_TEST_TOKEN_DO_NOT_PUBLISH'):
            with self.subTest(value=type(value).__name__):
                self.assertEqual(project_properties([{'name':'CPU Model','value':value}]), [])

    def test_units_types_unicode(self):
        from public_properties import project_properties
        rows=[{'name':' RAM   CAPACITY ','value':'512.0 gb'}, {'name':'CPU Count','value':'2'}, {'name':'Тип оперативной памяти','value':'ddr5'}]
        self.assertEqual(project_properties(rows), [('Количество процессоров','2'),('Объём оперативной памяти','512 GB'),('Тип оперативной памяти','DDR5')])
        for value in ('512 bananas','NaN GB','Infinity GB','-1 GB','512,5 GB'):
            self.assertEqual(project_properties([{'name':'RAM Capacity','value':value}]),[])

    def test_invalid_duplicate_fails_closed(self):
        from public_properties import project_properties
        self.assertEqual(project_properties([{'name':'CPU Model','value':'Intel Xeon'},{'name':'Модель процессора','value':None}]),[])

    def test_malformed_and_empty(self):
        from public_properties import project_properties, render_specs
        for raw in (None,{},'[]',42,[None,{},'x']):
            self.assertEqual(render_specs(project_properties(raw)), '')

    def test_internal_projection_not_public_product_column(self):
        conn=ProductRowsConn(APPROVED_PROPERTIES+FORBIDDEN_PROPERTIES)
        offer={'offer_id':50,'supplier_id':7,'stock_quantity':3,'retail_price':None,'price_status':'pending'}
        with patch.object(cc,'_eligible_offers_bulk',return_value={5:[{}]}),patch.object(cc,'_select_offer',return_value=offer):
            products=cc.build_response(conn,'products',{})
            properties=cc.build_response(conn,'product_properties',{})
        self.assertNotIn('_public_properties', products['rows'][0])
        self.assertEqual([(r['name'],r['value']) for r in properties['rows']],EXPECTED_PUBLIC)
        self.assertNotIn('secret-cost-marker',repr(properties))

    def test_forbidden_filter_and_sort(self):
        with patch.object(cc,'_product_rows',return_value=[]):
            for dataset in ('products','product_properties'):
                for payload in ({'properties':{'supplier_name':'x'}},{'sort':[{'column':'purchase_price'}]}):
                    with self.assertRaises(ValueError): cc.build_response(PropertyRowsConn([]),dataset,payload)


class SecurityRetestExtras(unittest.TestCase):
    def test_exact_alias_and_nfc(self):
        import unicodedata
        from public_properties import project_properties
        props=[{"name":unicodedata.normalize("NFD","Объём оперативной памяти"),"value":"512 GB"}, {"name":"RAM Capacity extra","value":"999 GB"}]
        self.assertEqual(project_properties(props), [("Объём оперативной памяти","512 GB")])

    def test_sql_selects_latest_by_timestamp_and_content_id(self):
        conn=PropertyRowsConn([{"id":5,"properties":APPROVED_PROPERTIES}])
        cc._property_rows(conn,[{"master_product_id":"5"}])
        sql,params=conn.calls[0]
        self.assertIn("DISTINCT ON (sp.master_product_id)",sql)
        self.assertIn("ORDER BY sp.master_product_id,c.updated_at DESC,c.id DESC",sql)
        self.assertEqual(params,([5],))

    def test_rejection_log_no_source_value(self):
        from public_properties import project_properties
        marker="secret-token-SEC01-CANARY"
        with self.assertLogs("public_properties",level="DEBUG") as log:
            self.assertEqual(project_properties([{"name":"CPU Model","value":marker}]),[])
        self.assertNotIn(marker," ".join(log.output))

    def test_real_stock_files_public_projection(self):
        import os
        from dataclasses import asdict
        from adapters.file_price import FilePriceAdapter
        from public_properties import project_properties, REGISTRY
        directory=os.getenv("ITPROVISION_PRICE_DIR","")
        if not directory or not os.path.isdir(directory):
            self.skipTest("real file directory not configured")
        approved={e[1] for e in REGISTRY}
        for profile in ("h3c","servers_stock"):
            with self.subTest(profile=profile):
                adapter=FilePriceAdapter(profile=profile,config={"price_dir":directory,"allow_network":False})
                try:
                    records=adapter.records()
                except FileNotFoundError:
                    self.skipTest("real stock file not found")
                self.assertGreater(len(records),0)
                offers=adapter.get_offers([c.external_id for c in adapter.get_categories()],"Москва")
                self.assertEqual(len(offers),len(records))
                self.assertFalse(any(o.prices for o in offers))
                self.assertTrue(any(o.stock for o in offers))
                for content in adapter.get_content([]):
                    props=[asdict(x) for x in content.properties]
                    projected=project_properties(props)
                    self.assertTrue(all(name in approved for name,value in projected))
                    self.assertEqual(projected,project_properties(props))

if __name__ == "__main__":
    unittest.main()
