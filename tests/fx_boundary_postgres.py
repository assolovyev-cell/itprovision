"""TB01–TB12. Проверки под фактическими логинами одноразового PG16."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import secrets
import time
import unittest

import psycopg

from db import connect, require_test_target
from fx_candidate import block_scope
from fx_trust_boundary import Verifier
from tests import fx_initial_admission_postgres as initial


def install():
    require_test_target()
    initial.install_scope()
    with connect(purpose="integration") as conn:
        conn.execute((initial.FOLDER/"INITIAL_ADMISSION.sql").read_text())
        conn.execute((initial.FOLDER.parent/"fx-proof-07"/"BOUNDARY.sql").read_text())


class Boundary(initial.InitialAdmissionPostgres):
    def test_t64_t67_and_initial_admission(self):
        require_test_target()
        key = secrets.token_bytes(32)
        with connect() as conn:
            conn.execute("INSERT INTO fx.tb_secret VALUES(true,%s)",(key,))
        self.exercise(Verifier(self.login,key))

    def deny(self, role, query, args=None):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.login(role) as conn:
            conn.execute(query,args)

    def boundary(self, v, master, calc, expiry, rub, scope, import_rub, add_usd, http_price, keys):
        global_id, currency, supplier, pair, product = keys

        def prepare(key, cid=None, until=expiry):
            return v.admission("prepare",key,cid,expires=until)

        def approve(key, token, cid=None):
            return v.admission("approve",key,cid,attempt=token)

        def execute(key, token, cid=None):
            return v.admission("execute",key,cid,attempt=token)

        def admit(key, cid=None):
            token = prepare(key,cid)
            self.assertIsNotNone(token)
            self.assertIsNone(execute(key,token,cid))
            self.assertEqual(approve(key,token,cid),token)
            self.assertEqual(execute(key,token,cid),token)
            self.assertIsNone(execute(key,token,cid))

        for role in ("service","admin","reader","activator","pricing","import"):
            self.deny(role,"SELECT * FROM fx.tb_secret")
            self.deny(role,"SET ROLE tb_guard")
            self.deny(role,"SET ROLE tb_apply")
            self.deny(role,"UPDATE fx.fx_risk_states SET state='NORMAL'")
        for query in ("SELECT fx.prepare_initial_admission(1,1,'bad',now())",
                      "SELECT fx.execute_initial_admission(1,'bad')"):
            with self.assertRaises(psycopg.errors.UndefinedFunction), self.login("service") as conn:
                conn.execute(query)
        for op in ("prepare","execute"):
            self.deny("service","SELECT fx.tb_admit(%s,%s)",('{"op":"'+op+'"}',bytes(32)))
        self.assertIsNone(prepare(product))
        self.assertIsNone(prepare(global_id,calc))
        print("TB01 TB02 direct proof denied")
        for table in ("fx.fx_calculation_states","fx.fx_context_scope_versions",
                      "master_product_prices","master_product_price_history","fx.tb_activation"):
            self.deny("activator",f"INSERT INTO {table} DEFAULT VALUES")
        self.deny("activator","SELECT fx.tb_activate('{}',%s)",(bytes(32),))
        self.deny("activator","UPDATE master_product_prices SET retail_price=1")
        print("TB04 activation denied")
        for role in ("import","pricing"):
            for table in ("fx.fx_procurement_receipts","fx.fx_calculation_contexts",
                          "fx.fx_offer_price_current","pricing_calculations","fx.tb_attempt"):
                self.deny(role,f"INSERT INTO {table} DEFAULT VALUES")
        self.assertEqual(rub["raw_amount"],Decimal("100000"))
        self.assertEqual(rub["raw_amount"].as_tuple().exponent,-21)
        print("TB08 nonowner import/pricing and direct denial")
        for key in keys[:-1]:
            admit(key)
        self.assertIsNone(approve(product,99999,calc))
        old = prepare(product,calc,datetime.now(timezone.utc)+timedelta(seconds=2))
        self.assertIsNotNone(old)
        self.assertEqual(approve(product,old,calc),old)
        time.sleep(2.1)
        self.assertIsNone(execute(product,old,calc))
        print("TB05 expired")
        token = prepare(product,calc)
        self.assertGreater(token,old)
        self.assertIsNone(approve(product,old,calc))
        self.assertIsNone(execute(product,old,calc))
        with self.login("admin") as conn:
            e = conn.execute("SELECT evidence FROM fx.tb_attempt WHERE id=%s",(token,)).fetchone()["evidence"]
            self.assertEqual(len(e["slots"]),24)
            self.assertEqual(e["calculation"]["receipt_id"],rub["id"])
        def available(offer, value):
            with connect() as conn:
                conn.execute("UPDATE supplier_offers SET available_for_order=%s WHERE id=%s",(value,offer))
        available(rub["offer_id"],False)
        self.assertIsNone(approve(product,token,calc))
        available(rub["offer_id"],True)
        self.assertEqual(approve(product,token,calc),token)
        available(rub["offer_id"],False)
        self.assertIsNone(execute(product,token,calc))
        available(rub["offer_id"],True)
        print("TB03 stale refused at approval and execute")
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda _:execute(product,token,calc),range(2)))
        self.assertCountEqual(outcomes,[None,token])
        self.assertIsNone(prepare(product,calc))
        print("TB06 supersession and admission CAS")
        with connect() as conn:
            conn.execute("REVOKE USAGE ON SEQUENCE master_product_price_history_id_seq FROM tb_apply")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            v.activate(master,calc)
        with connect() as conn:
            conn.execute("GRANT USAGE ON SEQUENCE master_product_price_history_id_seq TO tb_apply")
            for table in ("fx.fx_calculation_states","fx.fx_context_scope_versions","master_product_prices",
                          "master_product_price_history","fx.tb_activation"):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table}").fetchone())
        self.assertTrue(v.activate(master,calc))
        self.assertFalse(v.activate(master,calc))
        http_price(Decimal("100000"),"active")
        print("T64 PASS")
        self.deny("reader","SELECT * FROM fx.fx_recovery_approvals")
        with connect() as conn:
            conn.execute("REVOKE SELECT ON fx.fx_context_scope_versions FROM fx_initial_reader")
        http_price(None,"request")
        with connect() as conn:
            conn.execute("GRANT SELECT ON fx.fx_context_scope_versions TO fx_initial_reader")
        http_price(Decimal("100000"),"active")
        print("TB11 reader")

if __name__ == "__main__":
    unittest.main()
