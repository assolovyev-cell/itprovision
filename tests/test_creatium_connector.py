import hashlib
import hmac
import os
import unittest
from unittest.mock import patch

import creatium_connector as cc


class FakeConn:
    def __init__(self): self.calls=[]
    def execute(self, sql, params=None):
        self.calls.append((sql,params))
        if "to_regnamespace('fx')" in sql:
            return FakeResult({"present": False})
        raise AssertionError("DB call is not expected in this test")


class ConnectorContractTests(unittest.TestCase):
    def test_creatium_image_column_uses_file_object(self):
        from unittest.mock import patch
        with patch.dict("os.environ", {"ITPROVISION_PUBLIC_MEDIA_PREFIXES":"https://img.example/"}):
            self.assertEqual(cc._image_payload("https://img.example/item.jpg"),
                             {"file":"https://img.example/item.jpg"})
        self.assertIsNone(cc._image_payload(""))

    def test_unknown_dataset_rejected(self):
        with self.assertRaises(KeyError): cc.build_response(FakeConn(), "unknown", {})

    def test_products_contract_filter_sort_and_pagination(self):
        rows=[
            {"sku":"ITP-1","master_product_id":"1","title":"A","brand":"X","price":120.0,"qty":2},
            {"sku":"ITP-2","master_product_id":"2","title":"B","brand":"X","price":9.5,"qty":5},
            {"sku":"ITP-3","master_product_id":"3","title":"C","brand":"Y","price":25.0,"qty":1},
        ]
        with patch.object(cc,"_product_rows",return_value=rows):
            result=cc.build_response(FakeConn(),"products",{
                "properties":{"brand":"X"},
                "sort":[{"column":"price","direction":"asc"}],
                "limit":1,"skip":1})
        self.assertEqual(result["totalCount"],2)
        self.assertEqual([r["sku"] for r in result["rows"]],["ITP-1"])
        self.assertEqual(result["columns"][0]["id"],"sku")
        self.assertEqual(result["columns"][0]["type"],"string")

    def test_invalid_filter_and_sort_rejected(self):
        with patch.object(cc,"_product_rows",return_value=[]):
            with self.assertRaises(ValueError):
                cc.build_response(FakeConn(),"products",{"properties":{"drop_table":"x"}})
            with self.assertRaises(ValueError):
                cc.build_response(FakeConn(),"products",{"sort":[{"column":"not_a_column"}]})

    def test_properties_values_must_be_strings(self):
        with patch.object(cc,"_product_rows",return_value=[]):
            with self.assertRaises(ValueError):
                cc.build_response(FakeConn(),"products",{"properties":{"brand":123}})

    def test_fractional_pagination_rejected(self):
        with patch.object(cc,"_product_rows",return_value=[]):
            with self.assertRaises(ValueError): cc.build_response(FakeConn(),"products",{"limit":1.5})

    def test_negative_pagination_rejected(self):
        with patch.object(cc,"_product_rows",return_value=[]):
            with self.assertRaises(ValueError): cc.build_response(FakeConn(),"products",{"limit":-1})
            with self.assertRaises(ValueError): cc.build_response(FakeConn(),"products",{"skip":-1})

    def test_zero_limit_returns_all_when_under_guard(self):
        rows=[{"id":"1"},{"id":"2"}]
        with patch.object(cc,"_category_rows",return_value=rows):
            result=cc.build_response(FakeConn(),"categories",{"limit":0})
        self.assertEqual(len(result["rows"]),2)
        self.assertEqual(result["totalCount"],2)

    def test_zero_limit_guard_returns_413_candidate(self):
        with patch.object(cc,"_category_rows",return_value=[{"id":str(i)} for i in range(3)]), \
             patch.object(cc,"MAX_PAGE_SIZE",2):
            with self.assertRaises(OverflowError): cc.build_response(FakeConn(),"categories",{"limit":0})

    def test_signature_requires_matching_token_and_hmac(self):
        raw=b'{"limit":10}'
        with patch.dict(os.environ,{"CREATIUM_CONNECTOR_TOKEN":"table-token","CREATIUM_CONNECTOR_HMAC_SECRET":"secret"}):
            sig=hmac.new(b"secret",raw,hashlib.sha256).hexdigest()
            self.assertTrue(cc.validate_signature(raw,"table-token",sig))
            self.assertFalse(cc.validate_signature(raw,"wrong",sig))
            self.assertFalse(cc.validate_signature(raw,"table-token","bad"))

    def test_static_token_mode_when_hmac_is_not_configured(self):
        with patch.dict(os.environ,{"CREATIUM_CONNECTOR_TOKEN":"table-token","CREATIUM_CONNECTOR_HMAC_SECRET":""}):
            self.assertTrue(cc.validate_signature(b"{}","table-token",""))
            self.assertFalse(cc.validate_signature(b"{}","wrong",""))


class EligibilityConn:
    def __init__(self, category_enabled): self.category_enabled=category_enabled
    def execute(self, sql, params=None):
        if "SELECT id FROM master_products" in sql: return FakeResult({"id":5})
        if "FROM product_category_map pcm" in sql:
            return FakeResult([{"id":2,"name":"Категория","publish_enabled":self.category_enabled,"is_active":True,"source":"manual"}])
        if "FROM publisher_settings" in sql: return FakeResult({"enabled":True,"currency":"RUB"})
        raise AssertionError(sql)


class FakeResult:
    def __init__(self, value): self.value=value
    def fetchone(self): return self.value if isinstance(self.value,dict) else None
    def fetchall(self): return self.value if isinstance(self.value,list) else []


class PublicationEligibilityTests(unittest.TestCase):
    def test_request_price_not_evaluated_when_category_is_not_allowed(self):
        conn=EligibilityConn(category_enabled=False)
        with patch.object(cc,"_eligible_offers",return_value=[{"offer_id":1,"stock_quantity":2}]), \
             patch.object(cc,"_select_offer") as select:
            result=cc.product_eligibility(conn,5)
        select.assert_not_called()
        self.assertFalse(result["eligible"])
        self.assertIsNone(result["price_status"])
        self.assertIn("no_assigned_publication_enabled_category",result["reason_codes"])

    def test_request_price_evaluated_after_category_and_stock_filters(self):
        conn=EligibilityConn(category_enabled=True)
        with patch.object(cc,"_eligible_offers",return_value=[{"offer_id":1,"stock_quantity":2}]), \
             patch.object(cc,"_select_offer",return_value={"offer_id":1,"supplier_id":9,"stock_quantity":2,"price_status":"request"}) as select:
            result=cc.product_eligibility(conn,5)
        select.assert_called_once()
        self.assertTrue(result["eligible"])
        self.assertEqual(result["price_status"],"request")

class PublicationOfferSelectionTests(unittest.TestCase):
    def test_request_price_fallback_obeys_supplier_priority(self):
        rows=[
            {"offer_id":10,"supplier_id":1,"supplier_code":"low","supplier_priority":100,
             "reliability_score":0.9,"lead_time_days":1,"stock_quantity":5},
            {"offer_id":20,"supplier_id":2,"supplier_code":"high","supplier_priority":10,
             "reliability_score":0.7,"lead_time_days":4,"stock_quantity":2},
        ]
        with patch.object(cc, "_load_candidates", return_value=([], [])):
            chosen=cc._select_offer(FakeConn(),77,rows,"RUB",__import__('datetime').datetime.now(__import__('datetime').timezone.utc))
        self.assertEqual(chosen["offer_id"],20)
        self.assertEqual(chosen["price_status"],"request")
        self.assertIsNone(chosen["retail_price"])


    def test_multiple_suppliers_with_fresh_prices_use_shared_scoring(self):
        # Same scoring scenario as before; the stored retail amount now needs
        # an input snapshot. The test continues to require an active price.
        from tests.test_audit8_com_integration import raw, Rows, NOW, RULE, finance_test_profiles
        import pricing as p
        from decimal import Decimal as D
        rows=[raw(31,'100',supplier_priority=10,reliability_score=D('.8'),lead_time_days=D(2),stock_quantity=D(2)),
              raw(32,'80',supplier_priority=50,reliability_score=D('.9'),lead_time_days=D(1),stock_quantity=D(5))]
        rule=dict(RULE,markup_percent=D(50))
        _,meta=p._load_candidates(Rows(rows),77,NOW)
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=rule):
            decision,_=cc.financial_decision(None,77,meta,NOW)
            self.assertEqual(decision['candidate'].offer_id,32)
            record=dict(retail_price=D(120),calculation_retail_price=D(120),procurement_price=D(80),rule_id=1,
                explanation={'financial_snapshot_v2':p.financial_snapshot(decision)})
            selected=cc._select_offer(Rows(rows),77,rows,'RUB',NOW,retail_prices={32:record})
        self.assertEqual(selected["offer_id"],32)
        self.assertEqual(selected["price_status"],"active")
        self.assertEqual(selected['retail_price'],D(120))

    def test_stale_preferred_price_falls_back_to_request_when_no_fresh_price_is_returned(self):
        from datetime import datetime, timezone, timedelta
        now=datetime.now(timezone.utc)
        rows=[{"offer_id":41,"supplier_id":1,"supplier_code":"s1","supplier_priority":1,
               "reliability_score":0.9,"lead_time_days":1,"stock_quantity":3,
               "procurement_price":100,"currency":"RUB",
               "price_observed_at":now-timedelta(days=2),"freshness_policy":{}}]
        with patch.object(cc, "_load_candidates", return_value=([], [])):
            selected=cc._select_offer(FakeConn(),77,rows,"RUB",now)
        self.assertEqual(selected["price_status"],"request")



class PublisherStockEligibilityTests(unittest.TestCase):
    class RowsConn:
        def __init__(self, rows): self.rows=rows; self.sql=None
        def execute(self, sql, params=None): self.sql=sql; return self
        def fetchall(self): return [dict(r) for r in self.rows]

    def _row(self, **updates):
        from datetime import datetime, timezone
        row={"master_product_id":5,"offer_id":10,"supplier_id":1,"supplier_code":"supplier",
             "supplier_priority":10,"reliability_score":0.8,"freshness_policy":{},
             "available_for_order":True,"min_order_quantity":1,"multiplicity":1,
             "stock_quantity":3,"stock_observed_at":datetime.now(timezone.utc),
             "can_reserve_ok":True,"procurement_price":None,"currency":None,
             "price_observed_at":None,"supplier_product_id":20}
        row.update(updates); return row

    def test_fresh_positive_reservable_stock_is_eligible(self):
        from datetime import datetime, timezone
        conn=self.RowsConn([self._row()])
        result=cc._eligible_offers_bulk(conn,[5],datetime.now(timezone.utc))
        self.assertEqual(len(result[5]),1)

    def test_stale_stock_is_rejected(self):
        from datetime import datetime, timezone, timedelta
        conn=self.RowsConn([self._row(stock_observed_at=datetime.now(timezone.utc)-timedelta(hours=13))])
        self.assertEqual(cc._eligible_offers_bulk(conn,[5],datetime.now(timezone.utc)),{})

    def test_unknown_or_zero_stock_is_rejected(self):
        from datetime import datetime, timezone
        for quantity in (None,0):
            conn=self.RowsConn([self._row(stock_quantity=quantity)])
            self.assertEqual(cc._eligible_offers_bulk(conn,[5],datetime.now(timezone.utc)),{})

    def test_unreservable_offer_is_rejected(self):
        from datetime import datetime, timezone
        conn=self.RowsConn([self._row(can_reserve_ok=False)])
        self.assertEqual(cc._eligible_offers_bulk(conn,[5],datetime.now(timezone.utc)),{})

    def test_orderability_and_order_constraints_are_enforced(self):
        from datetime import datetime, timezone
        for changes in ({"available_for_order":False},{"min_order_quantity":2},{"multiplicity":5}):
            # The SQL filters these cases before rows are returned. This test
            # asserts the predicate remains present in the database selector.
            conn=self.RowsConn([])
            cc._eligible_offers_bulk(conn,[5],datetime.now(timezone.utc))
            self.assertIn("available_for_order IS DISTINCT FROM FALSE",conn.sql)
            self.assertIn("min_order_quantity<=1",conn.sql)
            self.assertIn("multiplicity<=1",conn.sql)

    def test_price_query_filters_stale_order_before_price_list_precedence(self):
        # Publisher delegates prices to the same current-price loader as Pricing.
        from tests.test_audit8_com_integration import raw, Rows, NOW, RULE, finance_test_profiles
        from datetime import timedelta
        from decimal import Decimal as D
        import pricing as p
        stock=raw(10,'100')
        rows=[raw(10,'100',price_observed_at=NOW-timedelta(days=2)),
              raw(10,'123.45',procurement_price_type='price_list',price_id=11)]
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=RULE):
            selected=cc._select_offer(Rows(rows),5,[stock],"RUB",NOW,retail_prices={})
        self.assertEqual(selected['procurement_price'],D('123.45'))
        self.assertEqual(selected['price_status'],'request')
        conn=self.RowsConn([])
        cc._eligible_offers_bulk(conn,[5],NOW)
        self.assertNotIn('FROM supplier_offer_prices',conn.sql)



if __name__ == "__main__": unittest.main()
