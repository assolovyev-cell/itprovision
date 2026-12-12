"""COM-04–06 slice: direct RUB, current-price proof and fail-closed publication."""
import unittest
from contextlib import contextmanager
from finance_pricing import financial_decision
from datetime import datetime, timezone, timedelta
from decimal import Decimal as D
from unittest.mock import patch
import pricing as p
import creatium_connector as cc

NOW=datetime(2026,12,8,12,tzinfo=timezone.utc)
RULE=dict(id=1,scope_type='global',scope_key='*',markup_percent=D(10),rounding_mode='ceil',rounding_step=D(1),is_active=True,updated_at=NOW)

def raw(oid=1, cost='100', **kw):
    row=dict(offer_id=oid,supplier_id=oid,supplier_code='supplier'+str(oid),adapter_code='ocs',
        reliability_score=D('.5'),supplier_priority=100,freshness_policy={},category_id=None,normalized_brand='brand',
        must_keep_rrc=False,lead_time_days=D(1),available_for_order=True,procurement_price=D(cost),currency='RUB',
        procurement_price_type='order',price_observed_at=NOW-timedelta(minutes=1),price_id=oid,
        rrp=None,rrp_observed_at=None,rrp_type=None,rrp_id=None,stock_quantity=D(5),quantity_is_lower_bound=False,
        stock_observed_at=NOW-timedelta(minutes=1),supplier_product_id=oid,vat_percent=D(20),last_seen_at=NOW-timedelta(minutes=2))
    row.update(kw);return row

class Rows:
    def __init__(self,rows): self.rows=rows
    def execute(self, sql, *args):
        self.sql = sql
        return self

    def fetchone(self):
        if "to_regnamespace('fx')" in self.sql:
            return {"present": False}
        raise AssertionError(self.sql)

    def fetchall(self): return [dict(r) for r in self.rows]

@contextmanager
def finance_test_profiles():
    company = {"version": "test", "treatment": {"output_vat_rate":"0", "profit_tax_rate":"0.25"}}
    supplier = {"version": "test", "treatment": {"input_vat_rate":"0.20",
        "price_includes_vat":True,"input_vat_recoverable":False}}
    with patch("finance_pricing.finance_schema_available", return_value=True), patch(
            "finance_pricing.active_profile", side_effect=lambda _,scope,now: company if scope == "company" else supplier):
        yield


class CommercialIntegration(unittest.TestCase):
    def test_fresh_price_list_survives_stale_order(self):
        rows=[raw(price_observed_at=NOW-timedelta(days=2)),raw(cost='110',procurement_price_type='price_list',price_id=2)]
        candidates,_=p._load_candidates(Rows(rows),7,NOW)
        self.assertEqual([(x.currency,x.procurement_price) for x in candidates],[('RUB',D(110))])
    def test_same_offer_different_currencies(self):
        rows=[raw(cost='10',currency='USD'),raw(cost='110',procurement_price_type='price_list',price_id=2)]
        candidates,_=p._load_candidates(Rows(rows),7,NOW)
        self.assertEqual({(x.currency,x.procurement_price) for x in candidates},{('USD',D(10)),('RUB',D(110))})
    def test_future_price_is_not_current(self):
        candidates,_=p._load_candidates(Rows([raw(price_observed_at=NOW+timedelta(seconds=1))]),7,NOW)
        self.assertEqual(candidates,[])
    def test_missing_from_latest_import_not_current(self):
        candidates,_=p._load_candidates(Rows([raw(last_seen_at=NOW)]),7,NOW)
        self.assertEqual(candidates,[])
    def test_fresh_rrp_survives_stale_preferred_rrp(self):
        rows=[raw(must_keep_rrc=True,rrp=D(130),rrp_type='end_user',rrp_id=9,rrp_observed_at=NOW-timedelta(days=2)),
              raw(must_keep_rrc=True,rrp=D(140),rrp_type='end_user_web',rrp_id=10,rrp_observed_at=NOW)]
        candidates,_=p._load_candidates(Rows(rows),7,NOW)
        self.assertEqual(len(candidates),1);self.assertEqual(candidates[0].rrp,D(140))
    def test_deterministic_tie(self):
        a=p.OfferCandidate(10,1,'a','RUB',D(100));b=p.OfferCandidate(2,2,'b','RUB',D(100))
        self.assertEqual(p.calculate_score([a,b])[0][2].offer_id,2)
        self.assertEqual(p.calculate_score([b,a])[0][2].offer_id,2)
    def test_future_stock_rejected(self):
        self.assertFalse(cc._fresh(raw(stock_observed_at=NOW+timedelta(seconds=1)),NOW))
    def test_legacy_price_without_proof_not_active(self):
        row=raw(cost='200')
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=RULE):
            result=cc._select_offer(Rows([row]),7,[row],'RUB',NOW,retail_prices={1:D(110)})
        self.assertIsNone(result['retail_price']);self.assertEqual(result['price_status'],'request')
    def test_next_commercially_valid_offer(self):
        rows=[raw(1,'100'),raw(2,'120')]
        _,meta=p._load_candidates(Rows(rows),7,NOW)
        with patch.object(p,'_rule_for',side_effect=lambda conn,mid,row,cur,now: dict(RULE,max_price=D(90)) if row['offer_id']==1 else RULE):
            decision=p._commercial_choice(None,7,meta,'RUB',NOW)
        self.assertEqual(decision['candidate'].offer_id,2);self.assertEqual(decision['retail'],D(132))
    def test_unknown_fx_does_not_trigger_fallback(self):
        rows=[raw(1,'100',adapter_code='file_price'),raw(2,'120')]
        _,meta=p._load_candidates(Rows(rows),7,NOW)
        with patch.object(p,'_rule_for',side_effect=lambda conn,mid,row,cur,now: dict(RULE,max_price=D(90)) if row['offer_id']==1 else RULE):
            decision=p._commercial_choice(None,7,meta,'RUB',NOW)
        self.assertEqual(decision['candidate'].offer_id,1);self.assertIsNone(decision['retail'])
    def test_verified_price_and_changed_inputs(self):
        row=raw();_,meta=p._load_candidates(Rows([row]),7,NOW)
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=RULE):
            d,_=financial_decision(None,7,meta,NOW)
            record=dict(retail_price=d['retail'],calculation_retail_price=d['retail'],procurement_price=D(100),rule_id=1,
                explanation={'financial_snapshot_v2':p.financial_snapshot(d)})
            self.assertEqual(cc._select_offer(Rows([row]),7,[row],'RUB',NOW,retail_prices={1:record})['retail_price'],D(110))
            for changed in [raw(cost='200'),raw(vat_percent=D(22)),raw(price_observed_at=NOW),raw(must_keep_rrc=True,rrp=D(110),rrp_type='end_user',rrp_id=10,rrp_observed_at=NOW)]:
                with self.subTest(changed=changed):
                    result=cc._select_offer(Rows([changed]),7,[changed],'RUB',NOW,retail_prices={1:record})
                    self.assertIsNone(result['retail_price'])
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=dict(RULE,markup_percent=D(11))):
            self.assertIsNone(cc._select_offer(Rows([row]),7,[row],'RUB',NOW,retail_prices={1:record})['retail_price'])
    def test_unknown_fx_blocks_numeric_even_with_direct_offer(self):
        row=raw();unknown=raw(2,'130',adapter_code='file_price')
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=RULE):
            result=cc._select_offer(Rows([row,unknown]),7,[row,unknown],'RUB',NOW,retail_prices={1:D(110)})
        self.assertIsNone(result['retail_price']);self.assertEqual(result['price_status'],'request')

class PricingWriteTests(unittest.TestCase):
    class DB:
        def __init__(self): self.calls=[]; self.calc=[]; self.updates=[]
        def __enter__(self): return self
        def __exit__(self,*a): return False
        def execute(self,sql,params=()):
            self.calls.append((sql,params));self.result=[]
            if 'SELECT id FROM master_products' in sql: self.result=[{'id':7}]
            elif 'INSERT INTO pricing_calculations' in sql and 'RETURNING id' in sql: self.calc.append(params);self.result=[{'id':10}]
            elif 'SELECT currency FROM master_product_prices' in sql: self.result=[{'currency':'RUB'},{'currency':'USD'}]
            elif 'UPDATE master_product_prices SET status' in sql: self.updates.append(params)
            return self
        def fetchall(self): return self.result
        def fetchone(self): return self.result[0] if self.result else None

    def run_fake(self, rows, rules):
        import sys,types
        candidates,meta=p._load_candidates(Rows(rows),7,NOW)
        db=self.DB();module=types.SimpleNamespace(connect=lambda **kwargs:db,jsonb=lambda x:x)
        with finance_test_profiles(), patch.dict(sys.modules,{'db':module}),patch.object(p,'_load_candidates',return_value=(candidates,meta)),patch.object(p,'_rule_for',side_effect=rules):
            result=p.run_pricing(master_product_ids=[7],currency='RUB')
        return result,db

    def test_run_pricing_persists_next_commercial_offer(self):
        result,db=self.run_fake([raw(1,'100'),raw(2,'120')],lambda conn,mid,row,cur,now: dict(RULE,max_price=D(90)) if row['offer_id']==1 else RULE)
        self.assertEqual(result['calculated'],1)
        self.assertEqual(db.calc[0][1],2)
        self.assertEqual(db.calc[0][4],D(132))
        self.assertIn('financial_snapshot_v2',db.calc[0][-1])
    def test_currency_scoped_run_does_not_invalidate_other_currency(self):
        result,db=self.run_fake([raw()],lambda *a:RULE)
        self.assertEqual(result['calculated'],1);self.assertEqual(db.updates,[])
    def test_calculation_proof_mismatch_fails_closed(self):
        row=raw();_,meta=p._load_candidates(Rows([row]),7,NOW)
        with finance_test_profiles(), patch.object(p,'_rule_for',return_value=RULE):
            d,_=financial_decision(None,7,meta,NOW)
            record=dict(retail_price=D(110),calculation_retail_price=D(110),procurement_price=D(100),rule_id=1,
                explanation={'financial_snapshot_v2':p.financial_snapshot(d)})
            for change in (dict(retail_price=D(111)),dict(calculation_retail_price=D(111)),dict(procurement_price=D(99)),dict(rule_id=2),dict(explanation={})):
                with self.subTest(change=change):
                    self.assertIsNone(cc._select_offer(Rows([row]),7,[row],'RUB',NOW,retail_prices={1:dict(record,**change)})['retail_price'])
            unknown=raw(2,'200',adapter_code='file_price')
            self.assertIsNone(cc._select_offer(Rows([row,unknown]),7,[row,unknown],'RUB',NOW,retail_prices={1:record})['retail_price'])

if __name__=='__main__': unittest.main()
