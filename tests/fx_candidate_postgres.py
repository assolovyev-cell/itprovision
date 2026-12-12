"""Only run on the isolated candidate cluster after the Migration Service stage."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import unittest

from db import connect, require_test_target
from fx_candidate import apply_candidate, block_scope, store_candidate_vector
from tests.test_fx_controls import global_versions


class FXCandidatePostgres(unittest.TestCase):
    def test_exact_observation_vector_and_concurrent_block(self):
        require_test_target()
        with self.assertRaises(RuntimeError):
            apply_candidate()
        raw = Decimal("99.123456789012345678901")
        with connect(purpose="integration") as conn:
            supplier = conn.execute("""INSERT INTO suppliers(code,name,adapter_code)
              VALUES ('fx_candidate_ci','Synthetic','test') RETURNING id""").fetchone()["id"]
            source = conn.execute("""INSERT INTO fx.fx_sources(code,kind)
              VALUES ('synthetic-ci','SYNTHETIC') RETURNING id""").fetchone()["id"]
            conn.execute("""INSERT INTO fx.fx_source_versions
              (source_id,revision,independence_group,adapter_code,environment,digest)
              VALUES (%s,1,'ci','synthetic','test',%s)""", (source, "a"*64))
            pair = conn.execute("""INSERT INTO fx.fx_source_pairs
              (source_id,source_revision,currency,quote_kind,role,ttl_seconds,poll_seconds)
              VALUES (%s,1,'USD','MID','RISK_MONITOR_ONLY',900,300) RETURNING id""", (source,)).fetchone()["id"]
            reading = conn.execute("""INSERT INTO fx.fx_rate_observations
              (pair_id,currency,role,raw_value,nominal,normalized_rate,effective_at,payload_digest,quality)
              VALUES (%s,'USD','RISK_MONITOR_ONLY',%s,1,99.1235,now(),%s,'VALID') RETURNING raw_value""",
              (pair, raw, "b"*64)).fetchone()
            self.assertEqual(reading["raw_value"], raw)
            vector = store_candidate_vector(conn, supplier, "USD", global_versions())
            store_candidate_vector(conn, supplier, "USD", global_versions())
            self.assertEqual(conn.execute("""SELECT jsonb_array_length(members) AS slots
              FROM fx.fx_resolved_vector_candidates WHERE digest=%s""", (vector.diagnostic_digest,)).fetchone()["slots"], 24)
            scope = conn.execute("""INSERT INTO fx.fx_scopes(scope_type,currency)
              VALUES ('CURRENCY','USD') RETURNING id""").fetchone()["id"]
            policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
              VALUES (%s,1,%s,'ci') RETURNING id""", (scope, "c"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_risk_states(scope_id,policy_id) VALUES (%s,%s)", (scope, policy))
        def block(actor):
            with connect(purpose="integration") as conn:
                return block_scope(conn, scope, 0, 0, "d"*64, actor)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(block, ("test-a", "test-b"))), [False, True])
        with connect(purpose="integration") as conn:
            self.assertEqual(conn.execute("SELECT generation FROM fx.fx_risk_states WHERE scope_id=%s",
                                          (scope,)).fetchone()["generation"], 1)
            replayed = block_scope(conn, scope, 1, 1, "d"*64, "test-replay")
            self.assertFalse(replayed)

    def test_worker_lost_lease_and_retry(self):
        import subprocess
        import sys

        from fx_jobs import claim, finish, heartbeat, retry

        require_test_target()
        with connect(purpose="integration") as conn:
            scope = conn.execute("""INSERT INTO fx.fx_scopes(scope_type,currency)
              VALUES ('CURRENCY','EUR') RETURNING id""").fetchone()["id"]
            policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
              VALUES (%s,1,%s,'ci') RETURNING id""", (scope, "e"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_risk_states(scope_id,policy_id) VALUES (%s,%s)", (scope, policy))
            conn.execute("""INSERT INTO fx.fx_jobs(scope_id,generation,job_type)
              VALUES (%s,0,'FX_RECALCULATE')""", (scope,))
        child_code = """
from db import connect, require_test_target
from fx_jobs import claim, heartbeat
import time

require_test_target()
with connect(purpose="integration") as conn:
    job = claim(conn, 60)
    if not heartbeat(conn, job["id"], job["lease_token"], 60):
        raise RuntimeError("FX heartbeat rejected")
print("LEASE_COMMITTED", flush=True)
time.sleep(60)
"""
        import tempfile
        import time

        with tempfile.TemporaryFile() as output:
            with subprocess.Popen([sys.executable, "-c", child_code], stdout=output) as child:
                try:
                    deadline = time.monotonic() + 10
                    while child.poll() is None and time.monotonic() < deadline:
                        output.seek(0)
                        if output.read() == b"LEASE_COMMITTED\n":
                            break
                        time.sleep(0.05)
                    else:
                        self.fail("child did not commit its job lease")
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=5)
        with connect(purpose="integration") as conn:
            first = conn.execute("""SELECT id,lease_token FROM fx.fx_jobs
              WHERE scope_id=%s AND status='running'""", (scope,)).fetchone()
            self.assertIsNotNone(first)
        with connect(purpose="integration") as conn:
            self.assertIsNone(claim(conn, 10))
            conn.execute("UPDATE fx.fx_jobs SET lease_until=clock_timestamp() WHERE id=%s", (first["id"],))
            second = claim(conn, 10)
            self.assertEqual(second["attempts"], 2)
            self.assertNotEqual(second["lease_token"], first["lease_token"])
            self.assertFalse(heartbeat(conn, first["id"], first["lease_token"], 10))
            self.assertFalse(finish(conn, first["id"], first["lease_token"], incident_epoch=0, policy_id=policy))
            self.assertTrue(retry(conn, second["id"], second["lease_token"]))
            self.assertIsNone(claim(conn, 10))
            conn.execute("UPDATE fx.fx_jobs SET run_after=clock_timestamp() WHERE id=%s", (first["id"],))
            third = claim(conn, 10)
            self.assertEqual(third["attempts"], 3)
            conn.execute("UPDATE fx.fx_risk_states SET generation=1 WHERE scope_id=%s", (scope,))
            self.assertFalse(finish(conn, third["id"], third["lease_token"], incident_epoch=third["incident_epoch"], policy_id=third["policy_id"]))
            self.assertTrue(retry(conn, third["id"], third["lease_token"]))
            self.assertEqual(conn.execute("SELECT status FROM fx.fx_jobs WHERE id=%s",
                                          (third["id"],)).fetchone()["status"], "failed")

    def test_single_claim_and_fence_incident_epoch_and_policy(self):
        from fx_jobs import claim, finish, heartbeat

        require_test_target()
        with connect(purpose="integration") as conn:
            scope = conn.execute("""INSERT INTO fx.fx_scopes(scope_type,currency)
                VALUES ('CURRENCY','CNY') RETURNING id""").fetchone()["id"]
            policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
                VALUES (%s,1,%s,'ci') RETURNING id""", (scope, "f"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_risk_states(scope_id,policy_id) VALUES (%s,%s)", (scope, policy))
            conn.execute("INSERT INTO fx.fx_jobs(scope_id,generation,job_type) VALUES (%s,0,'FX_RECALCULATE')", (scope,))

        def attempt(_):
            with connect(purpose="integration") as conn:
                return claim(conn, 60)

        with ThreadPoolExecutor(max_workers=2) as pool:
            job, = [result for result in pool.map(attempt, (1, 2)) if result is not None]

        def complete(conn):
            return finish(conn, job["id"], job["lease_token"], incident_epoch=job["incident_epoch"],
                          policy_id=job["policy_id"])

        with connect(purpose="integration") as conn:
            initial = conn.execute("SELECT lease_until FROM fx.fx_jobs WHERE id=%s", (job["id"],)).fetchone()
            self.assertTrue(heartbeat(conn, job["id"], job["lease_token"], 120))
            renewed = conn.execute("SELECT lease_until FROM fx.fx_jobs WHERE id=%s", (job["id"],)).fetchone()
            self.assertGreater(renewed["lease_until"], initial["lease_until"])
            conn.execute("UPDATE fx.fx_risk_states SET incident_epoch=1 WHERE scope_id=%s", (scope,))
            self.assertFalse(complete(conn))
            replacement = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
                VALUES (%s,2,%s,'ci') RETURNING id""", (scope, "a"*64)).fetchone()["id"]
            conn.execute("UPDATE fx.fx_risk_states SET incident_epoch=0,policy_id=%s WHERE scope_id=%s",
                         (replacement, scope))
            self.assertFalse(complete(conn))
            self.assertEqual(conn.execute("SELECT status FROM fx.fx_jobs WHERE id=%s",
                                          (job["id"],)).fetchone()["status"], "running")
