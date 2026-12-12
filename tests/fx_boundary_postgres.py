"""TB01–TB12. Проверки под фактическими логинами одноразового PG16."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import json
from hashlib import sha256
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
        # Только fixture видит все principals. У каждого проверяющего свой логин
        # и свой одноразовый ключ, без выбора ADMIN по аргументу запроса.
        def provision(role):
            key = secrets.token_bytes(32)
            with connect() as conn:
                conn.execute("INSERT INTO fx.tb_secret VALUES(%s,%s)",("fx_initial_"+role,key))
            return Verifier(partial(self.login,role),key)

        self.operator = provision("service")
        self.admin = provision("admin")
        self.activator = provision("activator")
        self.pricer = provision("pricing")
        self.ingest = provision("import").ingest
        self.stage = self.pricer.stage
        self.exercise(self)

    def deny(self, role, query, args=None):
        with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.login(role) as conn:
            conn.execute(query,args)

    def boundary(self, v, master, calc, expiry, rub, scope, import_rub, add_usd, http_price, keys):
        global_id, currency, supplier, pair, product = keys

        def prepare(key, cid=None, until=expiry):
            return self.operator.admission("prepare",key,cid,expires=until)

        def approve(key, token, cid=None):
            return self.admin.admission("approve",key,cid,attempt=token)

        def execute(key, token, cid=None):
            return self.operator.admission("execute",key,cid,attempt=token)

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
        with self.assertRaises(ValueError):
            self.operator.admission("approve",product,calc,attempt=1)
        # Даже корректный MAC из другой транзакции не переносится.
        with self.login("service") as conn:
            replay = self.operator._seal(conn, dict(op="execute",attempt=1))
        self.deny("service","SELECT fx.tb_admit(%s,%s)",replay)
        self.deny("admin","SELECT fx.tb_admit(%s,%s)",replay)
        self.assertIsNone(prepare(product,999999))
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
        self.deny("import","UPDATE supplier_offer_prices SET amount=1")
        with connect() as conn:
            conn.execute("REVOKE INSERT ON fx.fx_calculation_contexts FROM fx_initial_pricing")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            v.stage(master)
        with connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) n FROM pricing_calculations").fetchone()["n"],1)
            conn.execute("GRANT INSERT ON fx.fx_calculation_contexts TO fx_initial_pricing")
        print("TB08 nonowner import/pricing, rollback and direct denial")
        for key in keys[:-1]:
            admit(key)
        self.assertIsNone(approve(product,99999,calc))
        old = prepare(product,calc,datetime.now(timezone.utc)+timedelta(seconds=2))
        self.assertIsNotNone(old)
        self.assertEqual(approve(product,old,calc),old)
        self.assertIsNone(execute(global_id,old))
        time.sleep(2.1)
        self.assertIsNone(execute(product,old,calc))
        print("TB05 expired")
        superseded = prepare(product,calc)
        self.assertIsNotNone(superseded)
        self.assertEqual(approve(product,superseded,calc),superseded)
        with connect() as conn:
            doc = json.dumps(dict(scope=product,type="PRODUCT",inventory="synthetic control fixture v2"))
            conn.execute("""UPDATE fx.fx_initial_coverage SET revision=revision+1, coverage_digest=%s,inventory=%s
               WHERE scope_id=%s""",(sha256(doc.encode()).hexdigest(),doc,product))
        self.assertIsNone(execute(product,superseded,calc))
        token = prepare(product,calc)
        self.assertGreater(token,superseded)
        self.assertIsNone(execute(product,superseded,calc))
        self.assertGreater(token,old)
        self.assertIsNone(approve(product,old,calc))
        self.assertIsNone(execute(product,old,calc))
        with self.login("admin") as conn:
            e = conn.execute("SELECT evidence FROM fx.tb_attempt WHERE id=%s",(token,)).fetchone()["evidence"]
            self.assertEqual(json.loads(e["coverage"]["inventory"]),json.loads(doc))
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
        with connect() as conn:
            audit = conn.execute("""SELECT actor,admin_actor,executor_actor FROM fx.tb_applied x
                    JOIN fx.tb_attempt t ON t.id=x.attempt_id JOIN fx.fx_initial_audit a ON a.scope_id=x.scope_id
                    WHERE x.scope_id=%s""",(product,)).fetchone()
            self.assertEqual(tuple(audit.values()),("fx_initial_service","fx_initial_admin","fx_initial_service"))
        with self.assertRaises(psycopg.errors.UniqueViolation):
            with connect() as conn:
                conn.execute("""UPDATE fx.fx_initial_coverage SET revision=revision+1,
                    expires_at=expires_at+interval '1 hour' WHERE scope_id=%s""",(product,))
        print("TB06 supersession and admission CAS")
        with connect() as conn:
            conn.execute("REVOKE USAGE ON SEQUENCE master_product_price_history_id_seq FROM tb_apply")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.activator.activate(master,calc)
        with connect() as conn:
            conn.execute("GRANT USAGE ON SEQUENCE master_product_price_history_id_seq TO tb_apply")
            for table in ("fx.fx_calculation_states","fx.fx_context_scope_versions","master_product_prices",
                          "master_product_price_history","fx.tb_activation"):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table}").fetchone())
        self.assertTrue(self.activator.activate(master,calc))
        self.assertFalse(self.activator.activate(master,calc))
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


        # Изменяется один фактор за раз. После каждого отказа возвращаем исходный
        # синтетический fixture и проверяем положительный контроль тем же читателем.
        def mutate(sql, args=()):
            with connect() as conn:
                self.assertGreater(conn.execute(sql,args).rowcount,0)

        pending = v.stage(master)
        def differential(change, restore, expected="request"):
            mutate(change)
            self.assertFalse(self.activator.activate(master,pending))
            http_price(None,expected)
            mutate(restore)
            http_price(Decimal("100000"),"active")

        for key in keys:
            differential(f"UPDATE fx.fx_risk_states SET state='BLOCKED' WHERE scope_id={key}",
                         f"UPDATE fx.fx_risk_states SET state='NORMAL' WHERE scope_id={key}")
        differential("UPDATE fx.fx_batch_sources SET accepted=false","UPDATE fx.fx_batch_sources SET accepted=true")
        differential("UPDATE fx.supplier_fx_profiles SET enabled=false","UPDATE fx.supplier_fx_profiles SET enabled=true")
        differential("UPDATE finance_tax_profiles SET valid_until=valid_from+interval '1 second'",
                     "UPDATE finance_tax_profiles SET valid_until=NULL")
        differential("UPDATE pricing_rules SET markup_percent=8","UPDATE pricing_rules SET markup_percent=0")
        differential("UPDATE supplier_offer_stocks SET observed_at=observed_at-interval '30 days'",
                     "UPDATE supplier_offer_stocks SET observed_at=observed_at+interval '30 days'", "excluded")
        with connect() as conn:
            original = conn.execute("SELECT policy_id FROM fx.fx_risk_policy_current WHERE scope_id=%s",
                                    (global_id,)).fetchone()["policy_id"]
            changed = conn.execute("""INSERT INTO fx.fx_risk_policy_versions
                (scope_id,revision,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,digest,created_by)
                SELECT scope_id,revision+1,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,%s,'ci'
                FROM fx.fx_risk_policy_versions WHERE id=%s RETURNING id""",("0"*64,original)).fetchone()["id"]
        differential(f"UPDATE fx.fx_risk_policy_current SET policy_id={changed} WHERE scope_id={global_id}",
                     f"UPDATE fx.fx_risk_policy_current SET policy_id={original} WHERE scope_id={global_id}")
        self.assertTrue(self.activator.activate(master,pending))
        print("Five scope and policy/source/profile/tax/rule/stock differential checks PASS")

        u = add_usd()
        usd = scope("CURRENCY",currency="USD")
        admit(usd)
        mixed = v.stage(master)
        self.assertTrue(self.activator.activate(master,mixed))
        with connect() as conn:
            self.assertTrue(block_scope(conn,usd,1,0,"8"*64,"synthetic-ci"))
        http_price(Decimal("100000"),"active")
        print("T65 PASS")
        oid = u["id"]
        with self.assertRaises(psycopg.errors.RaiseException):
            mutate("UPDATE fx.fx_independent_procurement SET pricing_group='shared' WHERE offer_id=%s",(oid,))
        for group in ("rub-price","UNKNOWN","usd-price"):
            mutate("""UPDATE fx.fx_independent_procurement SET revision=revision+1,pricing_group=%s
                      WHERE offer_id=%s""",(group,oid))
            http_price(None,"request")
            accepted = self.activator.activate(master,v.stage(master))
            self.assertEqual(accepted,group=="usd-price")
        with connect() as conn:
            self.assertEqual(conn.execute("""SELECT count(*) n FROM fx.tb_history
                WHERE kind='fx_independent_procurement' AND object_id=%s""",(oid,)).fetchone()["n"],4)
        http_price(Decimal("100000"),"active")
        print("TB09 immutable history, revision and shared/unknown")

        replacement = import_rub("ocs-second-ci",2)
        self.assertEqual(replacement["master"],master)
        sid = replacement["supplier_id"]
        admit(scope("SUPPLIER",supplier=sid))
        admit(scope("SUPPLIER_CURRENCY",currency="RUB",supplier=sid))
        available(rub["offer_id"],False)
        b = replacement["offer_id"]
        mutate("""INSERT INTO fx.fx_independent_procurement
            (offer_id,receipt_id,source_digest,procurement_group,settlement_group,pricing_group,
             contract_group,exposure_currency,expires_at)
            VALUES (%s,%s,%s,'second-proc','second-settle','second-price','second-contract','RUB',%s)""",
            (b,replacement["id"],replacement["payload_digest"],expiry))
        for foreign in (False,True):
            available(oid,foreign)
            candidate = v.stage(master)
            self.assertTrue(self.activator.activate(master,candidate))
            http_price(Decimal("100000"),"active")
            with connect() as conn:
                self.assertEqual(conn.execute("SELECT selected_offer_id FROM master_product_prices").fetchone()
                                 ["selected_offer_id"],b)
            pending = v.stage(master)
            differential(f"UPDATE fx.fx_risk_states SET state='BLOCKED' WHERE scope_id={product}",
                         f"UPDATE fx.fx_risk_states SET state='NORMAL' WHERE scope_id={product}")
            self.assertTrue(self.activator.activate(master,pending))
        print("TB12 T67 PASS pure and attested mixed replacement")
        race = v.stage(master)
        with ThreadPoolExecutor(1) as pool:
            with connect() as conn:
                self.assertTrue(block_scope(conn,product,1,0,"9"*64,"synthetic-ci"))
                future = pool.submit(self.activator.activate,master,race)
                for _ in range(100):
                    waiting = conn.execute("""SELECT 1 FROM pg_locks WHERE NOT granted
                        AND relation='fx.fx_risk_states'::regclass""").fetchone()
                    if waiting:
                        break
                    time.sleep(.02)
                self.assertIsNotNone(waiting)
            self.assertFalse(future.result(timeout=10))
        http_price(None,"request")
        self.assertIsNone(prepare(product,race))
        with connect() as conn:
            conn.execute("UPDATE fx.fx_risk_states SET state='RECOVERY' WHERE scope_id=%s",(product,))
        self.assertIsNone(prepare(product,race))
        self.assertIsNone(execute(product,token,calc))
        print("T66 PASS TB07 TB10 rollback and concurrent CAS")


if __name__ == "__main__":
    unittest.main()
