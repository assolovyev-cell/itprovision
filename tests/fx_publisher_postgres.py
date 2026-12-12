"""HTTP acceptance on a separate disposable PG16 with the pinned FX candidate."""
import unittest

from tests import mvp_e2e_smoke


class FXPublisherPostgres(unittest.TestCase):
    def scenario(self, **kwargs):
        from db import require_test_target
        from creatium_connector import _fx_schema_present

        require_test_target()
        case = mvp_e2e_smoke.PublisherAlternativeSmoke()
        self.addCleanup(case.doCleanups)
        case.scenario(http_only=True, **kwargs)
        with case.connect() as conn:
            self.assertTrue(_fx_schema_present(conn))
            self.assertIsNotNone(conn.execute("SELECT to_regclass('fx.fx_risk_states') AS state").fetchone()["state"])
        self.assertEqual(case.calculate()["calculated"], 1)
        return case

    def test_t17_mixed_without_trusted_proof(self):
        self.scenario().public("request")

    def test_t21_rub_only_with_product_block(self):
        case = self.scenario(fx=False)
        with case.connect() as conn:
            scope = conn.execute("""INSERT INTO fx.fx_scopes(scope_type,master_product_id)
                VALUES ('PRODUCT',%s) RETURNING id""", (case.master,)).fetchone()["id"]
            policy = conn.execute("""INSERT INTO fx.fx_risk_policy_versions(scope_id,revision,digest,created_by)
                VALUES (%s,1,%s,'ci') RETURNING id""", (scope, "e"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.fx_risk_states(scope_id,policy_id) VALUES (%s,%s)", (scope, policy))
        case.public("request")

    def test_t32_public_fields_remain_unchanged(self):
        self.scenario().public("request")

    def test_t27_diagnostic_vector_does_not_authorize_price(self):
        from fx_candidate import store_candidate_vector
        from tests.test_fx_controls import global_versions

        case = self.scenario()
        with case.connect() as conn:
            store_candidate_vector(conn, case.by_city["RUB City"]["supplier_id"], "RUB", global_versions())
        case.public("request")

    def test_t28_schema_access_denied(self):
        case = self.scenario(fx=False)
        with case.connect() as conn:
            conn.execute("REVOKE USAGE ON SCHEMA fx FROM itprovision_test_runner")
        try:
            with case.connect() as conn:
                access = conn.execute("SELECT has_schema_privilege(current_user,'fx','USAGE') AS allowed").fetchone()
                self.assertFalse(access["allowed"])
            case.public("request")
        finally:
            with case.connect() as conn:
                conn.execute("GRANT USAGE ON SCHEMA fx TO itprovision_test_runner")

    def test_candidate_remains_rejected_by_backend_startup(self):
        from api import app
        from db import require_test_target
        from fastapi.testclient import TestClient

        require_test_target()
        with self.assertRaisesRegex(RuntimeError, r"011_fx_registry[.]sql"):
            with TestClient(app):
                self.fail("candidate unexpectedly accepted by startup")
