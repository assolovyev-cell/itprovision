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
        case.scenario(**kwargs)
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
