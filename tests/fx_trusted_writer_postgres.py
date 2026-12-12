"""Две изолированные реплики PG16. Реальные роли и транзакционные проверки."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import os
from pathlib import Path
import unittest

import psycopg
from psycopg.rows import dict_row

from db import connect, require_test_target

SQL = Path(__file__).resolve().parents[1] / "G1-MIG-01/candidates/fx-proof-03/TRUSTED_WRITER.sql"
CALL = "SELECT fx.write_direct_rub(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS id"


def install():
    require_test_target()
    payload = SQL.read_bytes()
    if sha256(payload).hexdigest() != os.environ["ITPROVISION_FX_WRITER_SHA256"]:
        raise RuntimeError("writer candidate digest mismatch")
    with connect(purpose="integration") as conn:
        conn.execute(payload.decode("utf-8"))


class WriterPostgres(unittest.TestCase):
    def setUp(self):
        require_test_target()
        self.stamp = datetime.now(timezone.utc)-timedelta(seconds=5)
        with connect(purpose="integration") as conn:
            self.supplier = conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
                VALUES (%s,'Synthetic writer','ocs') RETURNING id""", (self._testMethodName,)).fetchone()["id"]
            self.offer = self.create_offer(conn, self.supplier, "original")
            self.other_offer = self.create_offer(conn, self.supplier, "second")
            self.profile = conn.execute("""INSERT INTO fx.supplier_fx_profiles(supplier_id,currency,enabled)
                VALUES (%s,'RUB',true) RETURNING id""", (self.supplier,)).fetchone()["id"]
            self.version = self.create_version(conn, 1)
            conn.execute("INSERT INTO fx.supplier_fx_profile_current VALUES (%s,%s)", (self.profile,self.version))
            conn.execute("INSERT INTO fx.fx_direct_rub_admissions VALUES (%s,%s,'synthetic')",
                         (self.offer,self.supplier))

    def create_offer(self, conn, supplier, tag):
        product = conn.execute("INSERT INTO supplier_products(supplier_id,external_id) VALUES (%s,%s) RETURNING id",
                               (supplier,tag)).fetchone()["id"]
        return conn.execute("""INSERT INTO supplier_offers(supplier_product_id,shipment_city,available_for_order)
            VALUES (%s,'CI',true) RETURNING id""", (product,)).fetchone()["id"]

    def create_version(self, conn, revision):
        return conn.execute("""INSERT INTO fx.supplier_fx_profile_versions
            (profile_id,supplier_id,currency,revision,formula_type,effective_from,exposure_kind,digest,created_by)
            VALUES (%s,%s,'RUB',%s,'IDENTITY',%s,'PURE_RUB',%s,'ci') RETURNING id""",
            (self.profile,self.supplier,revision,self.stamp-timedelta(days=1),"a"*64)).fetchone()["id"]

    def role(self, name):
        return psycopg.connect(os.environ["DATABASE_URL"], user="fx_proof_"+name,
                               password=os.environ["FX_PROOF_"+name.upper()+"_PASSWORD"], row_factory=dict_row)

    def inputs(self):
        return [self.offer,"order","synthetic","file-1","row-1","100.125000000000000000001",
                self.stamp,self.version,0]

    def write(self, args):
        with self.role("writer") as conn:
            return conn.execute(CALL,args).fetchone()["id"]

    def owner(self):
        return connect(purpose="integration")

    def counts(self):
        with self.owner() as conn:
            return conn.execute("""SELECT
                (SELECT count(*) FROM supplier_sync_runs WHERE supplier_id=%s) AS runs,
                (SELECT count(*) FROM supplier_price_history WHERE offer_id=%s) AS histories,
                (SELECT count(*) FROM fx.fx_procurement_receipts WHERE offer_id=%s) AS receipts""",
                (self.supplier,self.offer,self.offer)).fetchone()

    def test_p01_through_p20(self):
        args = self.inputs()
        with self.subTest("P01 exact raw amount and normalized target"):
            receipt = self.write(args)
            with self.role("reader") as conn:
                row = conn.execute("SELECT * FROM fx.fx_procurement_receipts WHERE id=%s", (receipt,)).fetchone()
            self.assertEqual(row["raw_amount"],Decimal(args[5]))
            with self.owner() as conn:
                proof = conn.execute("SELECT normalized_rub,proof_status FROM fx.fx_procurement_snapshots WHERE id=%s",
                                     (row["procurement_snapshot_id"],)).fetchone()
            self.assertEqual(proof,{"normalized_rub":Decimal("100.13"), "proof_status":"UNKNOWN"})
        with self.subTest("P02 same run, offer, history and current pointer"):
            with self.owner() as conn:
                link = conn.execute("""SELECT r.supplier_id,r.status,r.is_complete,h.offer_id,h.price_type,
                     c.generation,c.state,h.amount,p.amount AS active_amount
                    FROM supplier_sync_runs r JOIN supplier_price_history h ON h.id=%s
                    JOIN fx.fx_offer_price_current c ON c.offer_id=h.offer_id AND c.price_type=h.price_type
                    JOIN supplier_offer_prices p ON p.id=c.legacy_price_id WHERE r.id=%s""",
                    (row["history_id"],row["sync_run_id"])).fetchone()
            self.assertEqual(link,dict(supplier_id=self.supplier,status="success",is_complete=True,
                             offer_id=self.offer,price_type="order",generation=1,state="UNKNOWN",
                             amount=Decimal("100.125"),active_amount=Decimal("100.125")))
        baseline = self.counts()
        with self.subTest("P03 retry leaves counts and observation unchanged"):
            self.assertEqual(self.write(args),receipt)
            self.assertEqual(self.counts(),baseline)
        with self.subTest("P04 same identity different payload"):
            variant = args.copy()
            variant[5] = "101"
            with self.assertRaises(psycopg.errors.UniqueViolation):
                self.write(variant)
        with self.subTest("P05 cannot supply an existing run, even for this supplier"):
            with self.assertRaises(psycopg.errors.UndefinedFunction), self.role("writer") as conn:
                conn.execute("SELECT fx.write_direct_rub(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", args+[row["sync_run_id"]])
        with self.subTest("P06 wrong offer"):
            variant = args.copy()
            variant[0] = self.other_offer
            with self.assertRaises(psycopg.errors.NoDataFound):
                self.write(variant)
        with self.subTest("P07 wrong source"):
            variant = args.copy()
            variant[2] = "unknown"
            with self.assertRaises(psycopg.errors.NoDataFound):
                self.write(variant)
        new = args.copy()
        new[3] = "file-2"
        new[6] += timedelta(seconds=1)
        new[8] = 1
        with self.subTest("P08 stale profile"):
            variant = new.copy()
            variant[7] += 100
            with self.assertRaises(psycopg.errors.InvalidParameterValue):
                self.write(variant)
        with self.subTest("P09 stale generation"):
            variant = new.copy()
            variant[8] = 0
            with self.assertRaises(psycopg.errors.SerializationFailure):
                self.write(variant)
        with self.subTest("P10 stale observation rolls inserted run back"):
            variant = new.copy()
            variant[6] = args[6]
            with self.assertRaises(psycopg.errors.InvalidParameterValue):
                self.write(variant)
            self.assertEqual(self.counts(),baseline)
        with self.subTest("P11 invalid amounts"):
            for value in ("NaN","Infinity","-Infinity","0","-1","100000000000000","1."+"1"*61):
                variant = new.copy()
                variant[5] = value
                with self.assertRaises(psycopg.errors.InvalidParameterValue):
                    self.write(variant)
        with self.subTest("P12 legacy overflow"):
            variant = new.copy()
            variant[5] = "99999999999999.9999999"
            with self.assertRaises(psycopg.errors.NumericValueOutOfRange):
                self.write(variant)
        with self.subTest("P13 future observation"):
            variant = new.copy()
            variant[6] += timedelta(days=1)
            with self.assertRaises(psycopg.errors.InvalidParameterValue):
                self.write(variant)
        with self.subTest("P14 explicit rollback"):
            with self.role("writer") as conn:
                conn.execute(CALL,new).fetchone()
                conn.rollback()
            self.assertEqual(self.counts(),baseline)
        with self.subTest("P15 reader cannot invoke writer"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.role("reader") as conn:
                conn.execute(CALL,new)
        with self.subTest("P16 writer cannot insert or escalate"):
            for sql in ("INSERT INTO fx.fx_procurement_receipts DEFAULT VALUES",
                        "UPDATE fx.fx_risk_states SET state='NORMAL'",
                        "SET ROLE itprovision_test_runner"):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.role("writer") as conn:
                    conn.execute(sql)
        with self.subTest("P17 reader cannot modify existing receipt"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.role("reader") as conn:
                conn.execute("DELETE FROM fx.fx_procurement_receipts")
        with self.subTest("P18 ownership does not permit mutation through DML"):
            with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), self.owner() as conn:
                conn.execute("TRUNCATE fx.fx_procurement_receipts")
        with self.subTest("P19 concurrent replay creates one receipt"):
            new[5] = "100.125"
            with ThreadPoolExecutor(max_workers=2) as pool:
                ids = list(pool.map(self.write,(new,new)))
            self.assertEqual(ids[0],ids[1])
            self.assertEqual(self.counts(),{key:value+1 for key,value in baseline.items()})
            with self.owner() as conn:
                amount = conn.execute("""SELECT p.normalized_rub FROM fx.fx_procurement_receipts r
                    JOIN fx.fx_procurement_snapshots p ON p.id=r.procurement_snapshot_id WHERE r.id=%s""",
                    (ids[0],)).fetchone()["normalized_rub"]
            self.assertEqual(amount,Decimal("100.12"))
        with self.subTest("P20 superseded profile fails before writes"):
            with self.owner() as conn:
                current = self.create_version(conn,2)
                conn.execute("UPDATE fx.supplier_fx_profile_current SET version_id=%s WHERE profile_id=%s",
                             (current,self.profile))
            new[3] = "file-3"
            new[8] = 2
            with self.assertRaises(psycopg.errors.InvalidParameterValue):
                self.write(new)


    def test_p21_stage_actual_calculation_without_publisher_admission(self):
        from fx_writer_context_candidate import stage_calculation_context
        from tests import mvp_e2e_smoke

        case = mvp_e2e_smoke.PublisherAlternativeSmoke()
        self.addCleanup(case.doCleanups)
        case.scenario(fx=False, http_only=True)
        offer = case.by_city["RUB City"]["id"]
        supplier = case.by_city["RUB City"]["supplier_id"]
        stamp = datetime.now(timezone.utc)
        self.supplier = supplier
        self.stamp = stamp
        with self.owner() as conn:
            self.profile = conn.execute("""INSERT INTO fx.supplier_fx_profiles(supplier_id,currency,enabled)
                VALUES (%s,'RUB',true) RETURNING id""", (supplier,)).fetchone()["id"]
            version = self.create_version(conn, 1)
            conn.execute("INSERT INTO fx.supplier_fx_profile_current VALUES (%s,%s)", (self.profile,version))
            conn.execute("INSERT INTO fx.fx_direct_rub_admissions VALUES (%s,%s,'synthetic')", (offer,supplier))

        receipt = self.write([offer,"order","synthetic","file-calc","row","100000",stamp,version,0])
        self.assertEqual(case.calculate()["calculated"],1)
        with self.owner() as conn:
            calc = conn.execute("SELECT id FROM pricing_calculations WHERE master_product_id=%s ORDER BY id DESC LIMIT 1",
                                (case.master,)).fetchone()["id"]
        self.assertTrue(stage_calculation_context(calc))
        self.assertFalse(stage_calculation_context(calc))
        with self.owner() as conn:
            context = conn.execute("""SELECT ctx.retail_price,r.id AS receipt_id,s.state
                FROM fx.fx_calculation_contexts ctx
                JOIN fx.fx_procurement_receipts r ON r.procurement_snapshot_id=ctx.procurement_snapshot_id
                JOIN fx.fx_offer_price_current s ON s.procurement_snapshot_id=r.procurement_snapshot_id
                WHERE ctx.calculation_id=%s""", (calc,)).fetchone()
        self.assertEqual(context,{"retail_price":Decimal("100000"),"receipt_id":receipt,"state":"UNKNOWN"})
        case.public("request")


if __name__ == "__main__":
    install()
    unittest.main()
