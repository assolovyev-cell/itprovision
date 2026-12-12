"""Живые policy versions и разделение наследования/состояния на disposable PG16."""
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import unittest

import psycopg
from psycopg.rows import dict_row

from db import connect, require_test_target
from fx_scope_proof import policy_vector, scope_snapshot
from tests import fx_batch_postgres

SQL = Path(__file__).resolve().parents[1] / "G1-MIG-01/candidates/fx-proof-05/PUBLICATION.sql"


def install():
    require_test_target()
    payload = SQL.read_bytes()
    if sha256(payload).hexdigest() != os.environ["ITPROVISION_FX_SCOPE_SHA256"]:
        raise RuntimeError("scope candidate digest mismatch")
    with connect(purpose="integration") as conn:
        conn.execute(payload.decode())


class ScopePostgres(unittest.TestCase):
    def test_inheritance_uses_live_versions_without_admitting_missing_state(self):
        require_test_target()
        with connect(purpose="integration") as conn:
            sid = conn.execute("INSERT INTO suppliers(code,name,adapter_code) VALUES ('scope-ci','Scope','test') RETURNING id").fetchone()["id"]
            global_id = conn.execute("INSERT INTO fx.fx_scopes(scope_type) VALUES ('GLOBAL') RETURNING id").fetchone()["id"]
            curr_id = conn.execute("INSERT INTO fx.fx_scopes(scope_type,currency) VALUES ('CURRENCY','RUB') RETURNING id").fetchone()["id"]
            rows = [{"id":global_id,"supplier_id":None,"currency":None,"scope_type":"GLOBAL"},
                    {"id":curr_id,"supplier_id":None,"currency":"RUB","scope_type":"CURRENCY"}]
            self.assertIsNone(policy_vector(conn,sid,rows))
            for scope, rise in ((global_id,3),(curr_id,4)):
                policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions
                    (scope_id,revision,rise_percent,drop_pp,drop_relative,settlement_ttl_seconds,digest,created_by)
                    VALUES (%s,1,%s,3,20,259200,%s,'ci') RETURNING id""", (scope,rise,"a"*64)).fetchone()["id"]
                conn.execute("INSERT INTO fx.fx_risk_policy_current VALUES (%s,%s)", (scope,policy))
            recalc = conn.execute("""INSERT INTO fx.fx_recalculation_policy_versions(scope_id,revision,auto_enabled,mode,
              rise_trigger_percent,fall_trigger_percent,delay_seconds,interval_seconds,batch_size,max_attempts,max_wait_seconds,digest,created_by)
              VALUES (%s,1,true,'ANY_CHANGE',0.5,0.5,300,900,250,3,1800,%s,'ci') RETURNING id""",
              (global_id,"b"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_recalculation_policy_current VALUES (%s,%s)",(global_id,recalc))
            notification = conn.execute("""INSERT INTO fx.fx_notification_policy_versions
              (scope_id,revision,fall_notify_percent,digest,created_by)
              VALUES (%s,1,10,%s,'ci') RETURNING id""",(global_id,"c"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_notification_policy_current VALUES (%s,%s)",(global_id,notification))
            for provider in ("CBR","SUPPLIER","MARKET"):
                poll = conn.execute("""INSERT INTO fx.fx_poll_policy_versions
                  (scope_id,source_kind,revision,poll_seconds,digest,created_by)
                  VALUES (%s,%s,1,900,%s,'ci') RETURNING id""",(global_id,provider,"d"*64)).fetchone()["id"]
                conn.execute("INSERT INTO fx.fx_poll_policy_current VALUES (%s,%s,%s)",(global_id,provider,poll))
            vector, members = policy_vector(conn,sid,rows)
            self.assertEqual(len(vector.members),24)
            self.assertEqual(len(members),7)
            self.assertEqual(dict(dict(vector.values)["risk"])["rise_percent"],4)
            self.assertIsNone(scope_snapshot(conn,1,sid,datetime.now(timezone.utc)))
            conn.execute("DELETE FROM fx.fx_risk_policy_current WHERE scope_id=%s",(curr_id,))
            inherited,_ = policy_vector(conn,sid,rows)
            self.assertEqual(dict(dict(inherited.values)["risk"])["rise_percent"],3)
            self.assertNotEqual(vector.diagnostic_digest,inherited.diagnostic_digest)
            conn.execute("""GRANT SELECT ON fx.fx_risk_policy_current,fx.fx_risk_policy_versions,
                fx.fx_recalculation_policy_current,fx.fx_recalculation_policy_versions,
                fx.fx_notification_policy_current,fx.fx_notification_policy_versions,
                fx.fx_poll_policy_current,fx.fx_poll_policy_versions TO fx_proof_reader""")
        with psycopg.connect(os.environ["DATABASE_URL"],user="fx_proof_reader",
                             password=os.environ["FX_PROOF_READER_PASSWORD"],row_factory=dict_row) as reader:
            reader.read_only = True
            visible,_ = policy_vector(reader,sid,rows)
            self.assertEqual(visible.diagnostic_digest,inherited.diagnostic_digest)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(os.environ["DATABASE_URL"],user="fx_proof_reader",
                                 password=os.environ["FX_PROOF_READER_PASSWORD"]) as reader:
                reader.execute("DELETE FROM fx.fx_risk_policy_current")



if __name__ == "__main__":
    install()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ScopePostgres)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(fx_batch_postgres))
    unittest.main(defaultTest="suite")
