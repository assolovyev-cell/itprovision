"""Две одноразовые PostgreSQL 16 для полного синтетического API-прайса."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
import unittest
from urllib.request import urlopen
import psycopg

from db import connect, require_test_target
from fx_batch_pricing import stage_batch_price
from fx_import_batch import import_pinned_api_batch
from matching import run_matching
from tests.fx_trusted_writer_postgres import install as install_writer

SQL = Path(__file__).resolve().parents[1] / "G1-MIG-01/candidates/fx-proof-04/BATCH.sql"


def install():
    install_writer()
    data = SQL.read_bytes()
    if sha256(data).hexdigest() != os.environ["ITPROVISION_FX_BATCH_SHA256"]:
        raise RuntimeError("batch DDL digest mismatch")
    with connect(purpose="integration") as conn:
        conn.execute(data.decode())


class BatchPostgres(unittest.TestCase):
    def test_api_batch_and_finance(self):
        from api import add_company_tax_profile, add_supplier_tax_profile
        from finance_profiles import CompanyProfile, SupplierProfile

        require_test_target()
        now = datetime.now(timezone.utc)-timedelta(seconds=30)
        with connect() as conn:
            supplier = conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
                VALUES ('ocs','Synthetic API','ocs') RETURNING id""").fetchone()["id"]
            profile = conn.execute("""INSERT INTO fx.supplier_fx_profiles(supplier_id,currency,enabled)
                VALUES (%s,'RUB',true) RETURNING id""", (supplier,)).fetchone()["id"]
            version = conn.execute("""INSERT INTO fx.supplier_fx_profile_versions
              (profile_id,supplier_id,currency,revision,formula_type,effective_from,exposure_kind,digest,created_by)
              VALUES (%s,%s,'RUB',1,'IDENTITY',%s,'PURE_RUB',%s,'ci') RETURNING id""",
              (profile,supplier,now-timedelta(hours=1),"c"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.supplier_fx_profile_current VALUES (%s,%s)", (profile,version))
            treatment = {"output_vat_rate":"0.22","profit_tax_rate":"0.25"}
            admin = {"username":"batch-ci"}
            add_company_tax_profile(CompanyProfile(version="batch",valid_from=now,treatment=treatment),admin,conn)
            add_supplier_tax_profile(supplier,SupplierProfile(version="batch",valid_from=now,
                treatment={"input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                           "deduction_evidence":"SYNTHETIC-CI-ONLY"}),admin,conn)

        amounts = ["100.125000000001","100.1250000000001","100.125000000000000000001","100."+"1"*60]
        payload = {"snapshot_id":"api-001","observed_at":now.isoformat(),"city":"CI","complete":True,
                   "categories":[{"category":"cat","name":"Synthetic"}],"rows":[
            {"product":{"itemId":f"item-{i}","category":"cat","partNumber":f"part-{i}","producer":"CI",
                        "itemName":f"Product {i}"},
             "price":{"order":{"value":price,"currency":"RUB"}},
             "locations":[{"location":"wh","type":"warehouse","quantity":{"value":"2"},"canReserve":True}],
             "isAvailableForOrder":True} for i,price in enumerate(amounts)]}
        served = {}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                content = served[self.path]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(content)
        server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        listener = Thread(target=server.serve_forever, daemon=True)
        listener.start()
        self.addCleanup(server.server_close)
        self.addCleanup(listener.join,5)
        self.addCleanup(server.shutdown)

        def prepare(document, path, *, admit=True):
            body = json.dumps(document,separators=(",",":")).encode()
            served[path] = body
            digest = sha256(body).hexdigest()
            if admit:
                with connect() as conn:
                    conn.execute("INSERT INTO fx.fx_batch_sources VALUES (%s,%s,'CI',%s,%s,true)",
                        (digest,supplier,document["observed_at"],body.decode()))
            return digest

        def run(path):
            def fetch():
                with urlopen(f"http://127.0.0.1:{server.server_port}{path}",timeout=5) as response:
                    return response.read()
            return import_pinned_api_batch(fetch,"CI")

        def counts():
            with connect() as conn:
                return conn.execute("""SELECT
                  (SELECT count(*) FROM supplier_sync_runs WHERE status='success') AS runs,
                  (SELECT count(*) FROM supplier_price_history) AS history,
                  (SELECT count(*) FROM fx.fx_procurement_receipts) AS receipts,
                  (SELECT count(*) FROM fx.fx_offer_price_current) AS pointers""").fetchone()

        digest = prepare(payload,"/good")
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run, ("/good","/good")))
        self.assertEqual([x["offers"] for x in outcomes],[4,4])
        initial = counts()
        self.assertEqual(initial,dict(runs=1,history=16,receipts=4,pointers=4))
        with connect() as conn:
            entries = conn.execute("""SELECT r.raw_amount,r.observed_at,r.sync_run_id
                FROM fx.fx_procurement_receipts r ORDER BY r.id""").fetchall()
            self.assertEqual([row["raw_amount"] for row in entries],list(map(Decimal,amounts)))
            self.assertEqual({row["observed_at"] for row in entries},{now})
            self.assertEqual(len({row["sync_run_id"] for row in entries}),1)
            run_id = entries[0]["sync_run_id"]
            self.assertEqual(conn.execute("SELECT digest FROM fx.fx_batch_imports WHERE run_id=%s",
                                         (run_id,)).fetchone()["digest"],digest)
        run("/good")
        self.assertEqual(counts(),initial)

        invalid = deepcopy(payload)
        invalid["snapshot_id"] = "api-002"
        invalid["observed_at"] = (now+timedelta(seconds=1)).isoformat()
        invalid["rows"][-1]["price"]["order"]["value"] = "100."+"1"*61
        prepare(invalid,"/invalid")
        with self.assertRaises((ValueError,psycopg.Error)):
            run("/invalid")
        self.assertEqual(counts(),initial)
        incomplete = deepcopy(invalid)
        incomplete["complete"] = False
        prepare(incomplete,"/incomplete",admit=False)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            run("/incomplete")
        self.assertEqual(counts(),initial)
        conflict = deepcopy(payload)
        conflict["rows"][-1]["price"]["order"]["value"] = "123"
        prepare(conflict,"/conflict",admit=False)
        with self.assertRaises(psycopg.errors.UniqueViolation):
            prepare(conflict,"/conflict",admit=True)
        with self.assertRaisesRegex(ValueError,"not admitted"):
            run("/conflict")
        self.assertEqual(counts(),initial)

        # Возбуждаем ошибку после первого указателя, при записи второго.
        late = deepcopy(payload)
        late["snapshot_id"] = "api-003"
        late["observed_at"] = (now+timedelta(seconds=2)).isoformat()
        prepare(late,"/late")
        with connect() as conn:
            conn.execute("""CREATE FUNCTION fx.ci_fail_second_pointer() RETURNS trigger
                LANGUAGE plpgsql SET search_path=pg_catalog AS $$
                BEGIN
                    IF NEW.generation=2 AND NEW.offer_id=(SELECT o.id FROM public.supplier_offers o
                         JOIN public.supplier_products p ON p.id=o.supplier_product_id WHERE p.external_id='item-1') THEN
                        RAISE EXCEPTION 'synthetic second pointer failure';
                    END IF;
                    RETURN NEW;
                END; $$""")
            conn.execute("""CREATE TRIGGER ci_fail_second_pointer BEFORE INSERT OR UPDATE ON fx.fx_offer_price_current
                            FOR EACH ROW EXECUTE FUNCTION fx.ci_fail_second_pointer()""")
        try:
            with self.assertRaisesRegex(psycopg.Error,"synthetic second pointer failure"):
                run("/late")
        finally:
            with connect() as conn:
                conn.execute("DROP TRIGGER ci_fail_second_pointer ON fx.fx_offer_price_current")
                conn.execute("DROP FUNCTION fx.ci_fail_second_pointer()")
        self.assertEqual(counts(),initial)
        with connect() as conn:
            self.assertEqual(conn.execute("SELECT array_agg(generation ORDER BY generation) AS g FROM fx.fx_offer_price_current")
                             .fetchone()["g"],[1,1,1,1])

        run_matching()
        with connect() as conn:
            master = conn.execute("""SELECT master_product_id FROM supplier_products
                                     WHERE supplier_id=%s AND external_id='item-0'""",
                                  (supplier,)).fetchone()["master_product_id"]
            self.assertIsNotNone(master)
            conn.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,min_margin_percent,rounding_step)
                          VALUES ('batch','product',%s,0,0,0.01)""", (str(master),))
        with connect() as conn:
            conn.execute("""CREATE FUNCTION fx.ci_fail_calculation_context() RETURNS trigger
                LANGUAGE plpgsql SET search_path=pg_catalog AS $$
                BEGIN RAISE EXCEPTION 'synthetic context failure'; END; $$""")
            conn.execute("""CREATE TRIGGER ci_fail_calculation_context BEFORE INSERT ON fx.fx_calculation_contexts
                FOR EACH ROW EXECUTE FUNCTION fx.ci_fail_calculation_context()""")
        try:
            with self.assertRaisesRegex(psycopg.Error,"synthetic context failure"):
                stage_batch_price(master)
        finally:
            with connect() as conn:
                self.assertIsNone(conn.execute("SELECT id FROM pricing_calculations WHERE master_product_id=%s",
                                                (master,)).fetchone())
                conn.execute("DROP TRIGGER ci_fail_calculation_context ON fx.fx_calculation_contexts")
                conn.execute("DROP FUNCTION fx.ci_fail_calculation_context()")
        calc = stage_batch_price(master)
        self.assertIsNotNone(calc)
        with connect() as conn:
            has_scope_candidate = conn.execute("""SELECT to_regclass(
              'fx.fx_publication_candidate') IS NOT NULL AS installed""").fetchone()["installed"]
        if has_scope_candidate:
            from fx_scope_proof import activate_calculation

            self.assertFalse(activate_calculation(master,calc))
            with connect() as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM fx.fx_calculation_states "
                                               "WHERE master_product_id=%s",(master,)).fetchone())
                self.assertIsNone(conn.execute("SELECT 1 FROM fx.fx_context_scope_versions "
                                               "WHERE calculation_id=%s",(calc,)).fetchone())
        with connect() as conn:
            row = conn.execute("""SELECT c.retail_price,c.explanation,x.procurement_snapshot_id
               FROM pricing_calculations c JOIN fx.fx_calculation_contexts x ON x.calculation_id=c.id
               WHERE c.id=%s""", (calc,)).fetchone()
            self.assertEqual(row["retail_price"],Decimal("100.13"))
            self.assertEqual(row["explanation"]["financial_snapshot_v2"]["finance"]["original_price"]["source_amount"],amounts[0])
            self.assertIsNone(conn.execute("SELECT 1 FROM master_product_prices WHERE master_product_id=%s",
                                            (master,)).fetchone())
            history = conn.execute("SELECT history_id FROM fx.fx_procurement_receipts LIMIT 1").fetchone()
        with self.assertRaisesRegex(psycopg.Error,"current transaction"), connect() as conn:
            conn.execute("SELECT fx.record_price_batch(%s,%s,%s::jsonb)",
                         (digest,run_id,json.dumps([history])))
        self.assertEqual(counts(),initial)

        with connect() as conn:
            previous_run = conn.execute("""INSERT INTO supplier_sync_runs(supplier_id,status,is_complete,offers_count)
                VALUES (%s,'success',true,4) RETURNING id""", (supplier,)).fetchone()["id"]
        with connect() as conn:
            with self.assertRaisesRegex(psycopg.Error,"originate in current transaction"), conn.transaction():
                conn.execute("UPDATE supplier_sync_runs SET finished_at=now() WHERE id=%s", (previous_run,))
                conn.execute("SELECT fx.record_price_batch(%s,%s,%s::jsonb)",
                             (digest,previous_run,json.dumps([history])))
        with connect() as conn:
            another_supplier = conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
                VALUES ('unrelated-ci','Synthetic','test') RETURNING id""").fetchone()["id"]
            wrong_run = conn.execute("""INSERT INTO supplier_sync_runs(supplier_id,status,is_complete,offers_count)
                VALUES (%s,'success',true,4) RETURNING id""", (another_supplier,)).fetchone()["id"]
            with self.assertRaisesRegex(psycopg.Error,"current transaction"), conn.transaction():
                conn.execute("SELECT fx.record_price_batch(%s,%s,%s::jsonb)",
                             (digest,wrong_run,json.dumps([history])))
        with connect() as conn:
            # Ни совпадение legacy input, ни сохранённый receipt не замещают generation.
            conn.execute("""UPDATE fx.fx_offer_price_current SET generation=generation+1
                 WHERE legacy_price_id IN (SELECT price.id FROM supplier_offer_prices price
                  JOIN supplier_offers o ON o.id=price.offer_id
                  JOIN supplier_products p ON p.id=o.supplier_product_id WHERE p.master_product_id=%s)""", (master,))
        self.assertIsNone(stage_batch_price(master))
        with connect() as conn:
            conn.execute("""UPDATE fx.fx_offer_price_current SET generation=generation-1
                 WHERE legacy_price_id IN (SELECT price.id FROM supplier_offer_prices price
                  JOIN supplier_offers o ON o.id=price.offer_id
                  JOIN supplier_products p ON p.id=o.supplier_product_id WHERE p.master_product_id=%s)""", (master,))
            conn.execute("UPDATE fx.supplier_fx_profiles SET enabled=false WHERE id=%s", (profile,))
        self.assertIsNone(stage_batch_price(master))

    def test_p11_unproven_existing_history_does_not_authorize_context(self):
        from importer import import_supplier
        from tests.finance_postgres_integration import DomesticFinanceFeed

        require_test_target()
        feed = DomesticFinanceFeed()
        import_supplier(feed,"Legacy test city")
        run_matching()
        with connect() as conn:
            row = conn.execute("""SELECT p.master_product_id, o.id AS offer_id
               FROM supplier_products p JOIN suppliers s ON s.id=p.supplier_id
               JOIN supplier_offers o ON o.supplier_product_id=p.id WHERE s.code=%s""",
               (feed.supplier_code,)).fetchone()
            self.assertIsNotNone(row["master_product_id"])
            self.assertIsNotNone(conn.execute("SELECT id FROM supplier_price_history WHERE offer_id=%s",
                                              (row["offer_id"],)).fetchone())
            self.assertIsNone(conn.execute("SELECT id FROM fx.fx_procurement_receipts WHERE offer_id=%s",
                                            (row["offer_id"],)).fetchone())
        self.assertIsNone(stage_batch_price(row["master_product_id"]))

    def test_nonowner_acl(self):
        require_test_target()
        dsn = os.environ["DATABASE_URL"]
        for statement in (
            "INSERT INTO fx.fx_procurement_receipts DEFAULT VALUES",
            "UPDATE fx.fx_offer_price_current SET state='VERIFIED'",
            "INSERT INTO fx.fx_calculation_contexts DEFAULT VALUES",
            "UPDATE fx.fx_risk_states SET state='NORMAL'",
            "UPDATE public.supplier_price_history SET amount=1",
            "SET ROLE fx_batch_definer",
            "SELECT fx.record_price_batch('none',0,'[]'::jsonb)",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with psycopg.connect(dsn,user="fx_batch_app",password="ci_batch_app_only") as conn:
                        conn.execute(statement)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(dsn,user="fx_proof_reader",password=os.environ["FX_PROOF_READER_PASSWORD"]) as conn:
                conn.execute("DELETE FROM fx.fx_procurement_receipts")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(dsn,user="fx_proof_writer",password=os.environ["FX_PROOF_WRITER_PASSWORD"]) as conn:
                conn.execute("SELECT fx.record_price_batch('none',0,'[]'::jsonb)")


if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--install"]:
        install()
    else:
        unittest.main()
