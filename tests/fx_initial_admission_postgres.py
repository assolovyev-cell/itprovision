"""Два независимых disposable PG16 для R05–R07."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.request import urlopen

import psycopg
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from db import connect, require_test_target
from fx_batch_pricing import stage_batch_price
from fx_candidate import block_scope
from fx_import_batch import import_pinned_api_batch
from fx_initial_admission import execute, prepare
from fx_scope_proof import activate_calculation
from matching import run_matching
from tests.fx_scope_postgres import install as install_scope
from tests.mvp_e2e_smoke import SmokeFeed
from importer import import_supplier

FOLDER = Path(__file__).resolve().parents[1] / "G1-MIG-01/candidates/fx-proof-06"


def install():
    install_scope()
    require_test_target()
    for name in ("INITIAL_ADMISSION.sql","TEST_READ_ACL.sql"):
        payload = (FOLDER / name).read_bytes()
        manifest = {filename:digest for digest,filename in (line.split() for line in (FOLDER/"SHA256SUMS.txt").read_text().splitlines())}
        if manifest[name] != sha256(payload).hexdigest():
            raise RuntimeError("INITIAL_ADMISSION artifact mismatch")
        with connect(purpose="integration") as conn:
            conn.execute(payload.decode())


class InitialAdmissionPostgres(unittest.TestCase):
    def login(self, principal):
        return psycopg.connect(os.environ["DATABASE_URL"],user=f"fx_initial_{principal}",
                               password=f"ci_initial_{principal}",row_factory=dict_row)

    def test_t64_t67_and_initial_admission(self):
        from api import (app,CategoryCreate, ProductCategoriesPut, PublisherSettingsPut,
                         create_master_category, assign_product_categories, put_publisher_settings,
                         add_company_tax_profile, add_supplier_tax_profile)
        from finance_profiles import CompanyProfile, SupplierProfile

        require_test_target()
        now = datetime.now(timezone.utc)-timedelta(seconds=30)
        expiry = now+timedelta(minutes=5)
        admin = {"username":"synthetic-fixture-setup"}
        identity = "initial-admission-ci"
        served = {}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                handler.send_response(200)
                handler.end_headers()
                handler.wfile.write(served[handler.path])
        server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        listener = Thread(target=server.serve_forever,daemon=True)
        listener.start()
        self.addCleanup(server.server_close)
        self.addCleanup(listener.join,5)
        self.addCleanup(server.shutdown)

        with connect() as conn:
            add_company_tax_profile(CompanyProfile(version="initial",valid_from=now,
                treatment={"output_vat_rate":"0.22","profit_tax_rate":"0.25"}),admin,conn)
            category = create_master_category(CategoryCreate(code=identity,name=identity,publish_enabled=True),admin,conn)["id"]
            put_publisher_settings(PublisherSettingsPut(enabled=True,currency="RUB"),admin,conn)

        def import_rub(code, n):
            payload = {"snapshot_id":f"initial-{n}","supplier_code":code,"observed_at":now.isoformat(),
                       "city":"CI","complete":True,"categories":[{"category":"cat","name":"Synthetic"}],
                       "rows":[{"product":{"itemId":identity,"category":"cat","partNumber":identity,"producer":identity,
                                           "itemName":identity},
                                "price":{"order":{"value":"100000.000000000000000000000","currency":"RUB"}},
                                "locations":[{"location":"wh","type":"warehouse","quantity":{"value":"2"},"canReserve":True}],
                                "isAvailableForOrder":True}]}
            body = json.dumps(payload,separators=(",",":")).encode()
            path = f"/rub-{n}"
            served[path] = body
            with connect() as conn:
                sid = conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
                    VALUES (%s,'Synthetic','ocs') RETURNING id""",(code,)).fetchone()["id"]
                profile = conn.execute("""INSERT INTO fx.supplier_fx_profiles(supplier_id,currency,enabled)
                  VALUES (%s,'RUB',true) RETURNING id""",(sid,)).fetchone()["id"]
                version = conn.execute("""INSERT INTO fx.supplier_fx_profile_versions(profile_id,supplier_id,currency,
                  revision,formula_type,effective_from,exposure_kind,digest,created_by)
                  VALUES (%s,%s,'RUB',1,'IDENTITY',%s,'PURE_RUB',%s,'ci') RETURNING id""",
                  (profile,sid,now-timedelta(hours=1),"a"*64)).fetchone()["id"]
                conn.execute("INSERT INTO fx.supplier_fx_profile_current VALUES (%s,%s)",(profile,version))
                conn.execute("INSERT INTO fx.fx_batch_sources VALUES (%s,%s,'CI',%s,%s,true)",
                             (sha256(body).hexdigest(),sid,now,body.decode()))
                add_supplier_tax_profile(sid,SupplierProfile(version="initial",valid_from=now,treatment={
                    "input_vat_rate":"0.22","price_includes_vat":True,"input_vat_recoverable":True,
                    "deduction_evidence":"SYNTHETIC-CI-ONLY"}),admin,conn)

            def fetch():
                with urlopen(f"http://127.0.0.1:{server.server_port}{path}",timeout=5) as response:
                    return response.read()
            self.assertEqual(import_pinned_api_batch(fetch,"CI")["offers"],1)
            run_matching()
            with connect() as conn:
                return conn.execute("""SELECT p.master_product_id AS master, r.* FROM fx.fx_procurement_receipts r
                    JOIN supplier_offers o ON o.id=r.offer_id JOIN supplier_products p ON p.id=o.supplier_product_id
                    WHERE r.supplier_id=%s""",(sid,)).fetchone()

        def scope(kind, *, currency=None, supplier=None, product=None, coverage=True):
            with connect() as conn:
                key = conn.execute("""INSERT INTO fx.fx_scopes(scope_type,currency,supplier_id,master_product_id)
                   VALUES (%s,%s,%s,%s) RETURNING id""",(kind,currency,supplier,product)).fetchone()["id"]
                if kind=="GLOBAL":
                    policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions
                      (scope_id,revision,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,digest,created_by)
                      VALUES (%s,1,3,3,20,259200,%s,'ci') RETURNING id""",(key,"b"*64)).fetchone()["id"]
                    recalc = conn.execute("""INSERT INTO fx.fx_recalculation_policy_versions(scope_id,revision,auto_enabled,mode,
                      rise_trigger_percent,fall_trigger_percent,delay_seconds,interval_seconds,batch_size,max_attempts,max_wait_seconds,digest,created_by)
                      VALUES (%s,1,true,'ANY_CHANGE',0.5,0.5,300,900,250,3,1800,%s,'ci') RETURNING id""",
                      (key,"c"*64)).fetchone()["id"]
                    notify = conn.execute("""INSERT INTO fx.fx_notification_policy_versions(scope_id,revision,fall_notify_percent,digest,created_by)
                      VALUES (%s,1,10,%s,'ci') RETURNING id""",(key,"d"*64)).fetchone()["id"]
                    conn.execute("INSERT INTO fx.fx_recalculation_policy_current VALUES (%s,%s)",(key,recalc))
                    conn.execute("INSERT INTO fx.fx_notification_policy_current VALUES (%s,%s)",(key,notify))
                    for src in ("CBR","SUPPLIER","MARKET"):
                        poll = conn.execute("""INSERT INTO fx.fx_poll_policy_versions(scope_id,source_kind,revision,poll_seconds,digest,created_by)
                          VALUES (%s,%s,1,900,%s,'ci') RETURNING id""",(key,src,"e"*64)).fetchone()["id"]
                        conn.execute("INSERT INTO fx.fx_poll_policy_current VALUES (%s,%s,%s)",(key,src,poll))
                else:
                    policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
                      VALUES (%s,1,%s,'ci-inherited-state-binding') RETURNING id""",(key,"f"*64)).fetchone()["id"]
                conn.execute("INSERT INTO fx.fx_risk_policy_current VALUES (%s,%s)",(key,policy))
                conn.execute("INSERT INTO fx.fx_risk_states(scope_id,policy_id) VALUES (%s,%s)",(key,policy))
                if coverage:
                    doc = json.dumps({"scope":key,"type":kind,"inventory":"independent control fixture"})
                    conn.execute("INSERT INTO fx.fx_initial_coverage VALUES (%s,%s,%s,%s,%s)",
                                 (key,kind,sha256(doc.encode()).hexdigest(),policy,expiry))
                return key

        def admit(key, calc=None):
            with self.login("service") as conn:
                digest = prepare(conn,key,expiry,calculation_id=calc)
                self.assertIsNotNone(digest)
                self.assertFalse(execute(conn,key,calculation_id=calc))
            with self.login("admin") as conn:
                self.assertTrue(conn.execute("SELECT fx.approve_initial_admission(%s,%s) AS ok",(key,digest)).fetchone()["ok"])
            with self.login("service") as conn:
                self.assertTrue(execute(conn,key,calculation_id=calc))
                self.assertFalse(execute(conn,key,calculation_id=calc))
            return digest

        def activate(master, calc):
            connection = self.login("activator")
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            return activate_calculation(master,calc,principal_connection=connection)

        rub = import_rub("ocs",1)
        master = rub["master"]
        with connect() as conn:
            assign_product_categories(master,ProductCategoriesPut(category_ids=[category]),admin,conn)
            conn.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,min_margin_percent,rounding_step)
                          VALUES ('initial','product',%s,0,0,0.01)""",(str(master),))
        calc = stage_batch_price(master)
        self.assertIsNotNone(calc)
        global_key = scope("GLOBAL")
        rub_key = scope("CURRENCY",currency="RUB")
        supplier_key = scope("SUPPLIER",supplier=rub["supplier_id"])
        pair_key = scope("SUPPLIER_CURRENCY",supplier=rub["supplier_id"],currency="RUB")
        product_key = scope("PRODUCT",product=master)
        self.assertFalse(activate(master,calc))
        with self.login("service") as conn:
            self.assertIsNone(prepare(conn,global_key,expiry,calculation_id=calc))
        for key in (global_key,rub_key,supplier_key,pair_key):
            admit(key)
        if os.getenv("FX_SUITE","").startswith("initial-tb-"):
            missing = os.environ["FX_SUITE"].endswith("1")
            with self.login("service") as conn:
                if missing:
                    self.assertIsNone(prepare(conn,product_key,expiry))
                    digest = "a"*64
                    self.assertTrue(conn.execute("""SELECT fx.prepare_initial_admission(scope_id,policy_id,%s,%s) ok
                        FROM fx.fx_risk_states WHERE scope_id=%s""",(digest,expiry,product_key)).fetchone()["ok"])
                else:
                    digest = prepare(conn,product_key,expiry,calculation_id=calc)
                    self.assertIsNotNone(digest)
            with self.login("admin") as conn:
                self.assertTrue(conn.execute("SELECT fx.approve_initial_admission(%s,%s) ok",(product_key,digest)).fetchone()["ok"])
            if not missing:
                with connect() as conn:
                    conn.execute("UPDATE supplier_offers SET available_for_order=false WHERE id=%s",(rub["offer_id"],))
            with self.login("service") as conn:
                self.assertFalse(execute(conn,product_key,calculation_id=None if missing else calc))
                self.assertTrue(conn.execute("SELECT fx.execute_initial_admission(%s,%s) ok",(product_key,digest)).fetchone()["ok"])
                conn.rollback()
            print("IA-R01 BEFORE REPRODUCED", "NO CALCULATION SUPPLIED" if missing else "STALE AFTER APPROVAL")
            return
        admit(product_key,calc)
        with self.subTest("IA09 activation rollback after pointer and price"):
            with connect() as conn:
                conn.execute("REVOKE USAGE ON SEQUENCE public.master_product_price_history_id_seq FROM fx_initial_activator")
            try:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    activate(master,calc)
            finally:
                with connect() as conn:
                    conn.execute("GRANT USAGE ON SEQUENCE public.master_product_price_history_id_seq TO fx_initial_activator")
                    for relation in ("fx.fx_calculation_states","public.master_product_prices","public.master_product_price_history"):
                        self.assertIsNone(conn.execute(f"SELECT 1 FROM {relation} WHERE master_product_id=%s",
                                                        (master,)).fetchone())
        self.assertTrue(activate(master,calc))

        with self.subTest("IA02 / IA03 / IA06 / IA08 / IA09"):
            for principal in ("reader","service"):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.login(principal) as conn:
                    conn.execute("SELECT fx.approve_initial_admission(%s,%s)",(global_key,"1"*64))
            for login,password in (("fx_proof_writer",os.environ["FX_PROOF_WRITER_PASSWORD"]),
                                   ("fx_batch_app","ci_batch_app_only")):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    with psycopg.connect(os.environ["DATABASE_URL"],user=login,password=password) as conn:
                        conn.execute("SELECT fx.approve_initial_admission(%s,%s)",(global_key,"1"*64))
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.login("admin") as conn:
                conn.execute("UPDATE fx.fx_risk_states SET state='NORMAL'")
            with connect() as conn:
                extra = [conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
                      VALUES (%s,'Synthetic isolated','test') RETURNING id""",(f"initial-extra-{i}",)).fetchone()["id"]
                         for i in range(4)]
            missing = scope("SUPPLIER",supplier=extra[0],coverage=False)
            with self.login("service") as conn:
                self.assertIsNone(prepare(conn,missing,expiry))
            stale = scope("SUPPLIER",supplier=extra[1])
            with self.login("service") as conn:
                self.assertIsNone(prepare(conn,stale,now))
                proof = prepare(conn,stale,expiry)
            with self.login("admin") as conn:
                self.assertTrue(conn.execute("SELECT fx.approve_initial_admission(%s,%s) AS ok",(stale,proof)).fetchone()["ok"])
            with connect() as conn:
                conn.execute("UPDATE fx.fx_risk_states SET generation=1 WHERE scope_id=%s",(stale,))
            with self.login("service") as conn:
                self.assertFalse(execute(conn,stale))
            race = scope("SUPPLIER",supplier=extra[2])
            with self.login("service") as conn:
                proof = prepare(conn,race,expiry)
            with self.login("admin") as conn:
                self.assertTrue(conn.execute("SELECT fx.approve_initial_admission(%s,%s) AS ok",(race,proof)).fetchone()["ok"])

            def attempt(_):
                with self.login("service") as conn:
                    return execute(conn,race)

            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(attempt,(1,2))),[False,True])

            rollback = scope("SUPPLIER",supplier=extra[3])
            with self.login("service") as conn:
                proof = prepare(conn,rollback,expiry)
            with self.login("admin") as conn:
                self.assertTrue(conn.execute("SELECT fx.approve_initial_admission(%s,%s) AS ok",(rollback,proof)).fetchone()["ok"])
            with self.login("service") as conn:
                self.assertTrue(execute(conn,rollback))
                conn.rollback()
            with connect() as conn:
                self.assertIsNone(conn.execute("SELECT 1 FROM fx.fx_initial_audit WHERE scope_id=%s",(rollback,)).fetchone())
                state = conn.execute("SELECT state,generation FROM fx.fx_risk_states WHERE scope_id=%s",(rollback,)).fetchone()
                self.assertEqual(state,{"state":"BLOCKED","generation":0})

        def http_price(price, status):
            def reader(**kwargs):
                if not kwargs.get("repeatable_read"):
                    return self.login("audit")
                connection = self.login("reader")
                connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
                connection.read_only = True
                return connection
            with patch.dict(os.environ, {"CREATIUM_CONNECTOR_TOKEN":"synthetic-initial",
                                         "CREATIUM_CONNECTOR_HMAC_SECRET":""}), patch("db.connect",side_effect=reader):
                with _scope_client(app) as client:
                    result = client.post("/creatium/connector/products",
                        headers={"X-ITProvision-Token":"synthetic-initial"},
                        json={"properties":{"master_product_id":str(master)}})
            self.assertEqual(result.status_code,200,result.text)
            row, = result.json()["rows"]
            self.assertEqual(row["price_status"],status)
            if price is None:
                self.assertIsNone(row["price"])
            else:
                self.assertEqual(Decimal(str(row["price"])),price)
            self.assertNotIn("supplier_id",row)
            self.assertNotIn("source_digest",row)

        with self.subTest("T64 / IA01 / IA07 / IA12"):
            http_price(Decimal("100000"),"active")
            with connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) AS n FROM fx.fx_initial_audit WHERE scope_id=ANY(%s)",
                    ([global_key,rub_key,supplier_key,pair_key,product_key],)).fetchone()["n"],5)
                actors = conn.execute("SELECT DISTINCT admin_actor,executor_actor FROM fx.fx_initial_audit").fetchall()
                self.assertEqual(actors,[{"admin_actor":"fx_initial_admin","executor_actor":"fx_initial_service"}])
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.login("reader") as conn:
                conn.execute("UPDATE fx.fx_risk_states SET state='NORMAL'")

        with self.subTest("IA10 versioned inheritance and stale parent"):
            from fx_scope_proof import scope_snapshot

            with connect() as conn:
                self.assertIsNotNone(scope_snapshot(conn,master,rub["supplier_id"],datetime.now(timezone.utc)))
                old = conn.execute("SELECT policy_id FROM fx.fx_risk_policy_current WHERE scope_id=%s",
                                   (global_key,)).fetchone()["policy_id"]
                changed = conn.execute("""INSERT INTO fx.fx_risk_policy_versions
                    (scope_id,revision,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,digest,created_by)
                    SELECT scope_id,revision+1,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,%s,'ci'
                    FROM fx.fx_risk_policy_versions WHERE id=%s RETURNING id""",("0"*64,old)).fetchone()["id"]
                conn.execute("UPDATE fx.fx_risk_policy_current SET policy_id=%s WHERE scope_id=%s",(changed,global_key))
                self.assertIsNone(scope_snapshot(conn,master,rub["supplier_id"],datetime.now(timezone.utc)))
                conn.rollback()
        with self.subTest("IA12 revoke and restore schema read"):
            with connect() as conn:
                conn.execute("REVOKE USAGE ON SCHEMA fx FROM fx_initial_reader")
            http_price(None,"request")
            with connect() as conn:
                conn.execute("GRANT USAGE ON SCHEMA fx TO fx_initial_reader")
            http_price(Decimal("100000"),"active")

        usd = SmokeFeed(identity,"USD")
        import_supplier(usd,"USD City")
        run_matching()
        with connect() as conn:
            u = conn.execute("""SELECT sp.master_product_id,o.id FROM supplier_offers o
               JOIN supplier_products sp ON sp.id=o.supplier_product_id JOIN suppliers s ON s.id=sp.supplier_id
               WHERE s.code=%s""",(usd.supplier_code,)).fetchone()
            self.assertEqual(u["master_product_id"],master)
            from currency_rates import CBR_CACHE_SOURCE,MOSCOW
            conn.execute("""INSERT INTO currency_rates(currency,rate,source,as_of)
                VALUES ('USD',92.12345,%s,%s)""",(CBR_CACHE_SOURCE,now.astimezone(MOSCOW).date()-timedelta(days=7)))
            foreign = conn.execute("""SELECT id,observed_at,amount FROM supplier_offer_prices
                WHERE offer_id=%s AND price_type='order'""",(u["id"],)).fetchone()
            conn.execute("""INSERT INTO fx.fx_independent_procurement
             (offer_id,receipt_id,source_digest,procurement_group,settlement_group,pricing_group,
              contract_group,exposure_currency,expires_at,foreign_price_id,foreign_observed_at,foreign_amount)
             VALUES (%s,%s,%s,'rub-proc','rub-settle','rub-price','rub-contract','RUB',%s,NULL,NULL,NULL),
                    (%s,NULL,%s,'usd-proc','usd-settle','usd-price','usd-contract','USD',%s,%s,%s,%s)""",
             (rub["offer_id"],rub["id"],rub["payload_digest"],expiry,u["id"],"7"*64,expiry,
              foreign["id"],foreign["observed_at"],foreign["amount"]))
        usd_key = scope("CURRENCY",currency="USD")
        admit(usd_key)
        mixed_calc = stage_batch_price(master)
        self.assertIsNotNone(mixed_calc)
        self.assertTrue(activate(master,mixed_calc))
        with connect() as conn:
            self.assertTrue(block_scope(conn,usd_key,1,0,"8"*64,"synthetic-ci"))
        with self.subTest("T65 / IA11"):
            from currency_rates import MOSCOW
            from finance_pricing import reference_fx
            from creatium_connector import _eligible_offers

            with connect() as conn:
                self.assertIsNone(reference_fx(conn,"USD",datetime.now(MOSCOW)))
                self.assertIn(u["id"], {row["offer_id"] for row in _eligible_offers(conn,master,datetime.now(timezone.utc))})
                self.assertEqual(conn.execute("SELECT state FROM fx.fx_risk_states WHERE scope_id=%s",
                                              (usd_key,)).fetchone()["state"],"BLOCKED")
            http_price(Decimal("100000"),"active")
            with connect() as conn:
                conn.execute("UPDATE fx.fx_independent_procurement SET pricing_group='rub-price' WHERE offer_id=%s",(u["id"],))
            http_price(None,"request")
            with connect() as conn:
                conn.execute("UPDATE fx.fx_independent_procurement SET pricing_group='usd-price' WHERE offer_id=%s",(u["id"],))
        race_calc = stage_batch_price(master)
        self.assertIsNotNone(race_calc)
        from concurrent.futures import ThreadPoolExecutor

        def block_product():
            with connect() as conn:
                return block_scope(conn,product_key,1,0,"9"*64,"synthetic-ci")

        with ThreadPoolExecutor(max_workers=2) as pool:
            blocking = pool.submit(block_product)
            activating = pool.submit(activate,master,race_calc)
            self.assertTrue(blocking.result(timeout=10))
            self.assertIn(activating.result(timeout=10),(True,False))
        with self.subTest("T66 / IA05 / IA08 concurrent block and activation"):
            http_price(None,"request")
            with self.login("service") as conn:
                self.assertFalse(execute(conn,product_key,calculation_id=calc))
        replacement = import_rub("ocs-second-ci",2)
        self.assertEqual(replacement["master"],master)
        admit(scope("SUPPLIER",supplier=replacement["supplier_id"]))
        admit(scope("SUPPLIER_CURRENCY",currency="RUB",supplier=replacement["supplier_id"]))
        with connect() as conn:
            conn.execute("UPDATE supplier_offers SET available_for_order=false WHERE id=%s",(rub["offer_id"],))
        newer = stage_batch_price(master)
        self.assertIsNotNone(newer)
        with self.subTest("T67 mixed and pure RUB"):
            self.assertFalse(activate(master,newer))
            http_price(None,"request")
            with connect() as conn:
                conn.execute("UPDATE supplier_offers SET available_for_order=false WHERE id=%s",(u["id"],))
            self.assertFalse(activate(master,newer))
            http_price(None,"request")


def _scope_client(app):
    # TestClient без lifecycle, startup reject проверяется в прежней реплике.
    from contextlib import closing
    return closing(TestClient(app))


if __name__ == "__main__":
    install()
    unittest.main()
