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
