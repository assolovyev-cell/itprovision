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

    def test_procurement_input_binding_is_not_release_authority(self):
        from datetime import timedelta
        from decimal import Decimal
        from fx_procurement_inputs import load_rub_procurement_inputs

        case = self.scenario()
        rub, usd = (case.by_city[city] for city in ("RUB City", "FX City"))
        with case.connect() as conn:
            history = conn.execute("""SELECT id,price_type,observed_at
              FROM supplier_price_history WHERE offer_id=%s""", (rub["id"],)).fetchone()
            runs = [conn.execute("""SELECT id FROM supplier_sync_runs WHERE supplier_id=%s
                     AND status='success'""", (offer["supplier_id"],)).fetchone()["id"] for offer in (rub, usd)]
            supplier = rub["supplier_id"]
            profile = conn.execute("""INSERT INTO fx.supplier_fx_profiles(supplier_id,currency,enabled)
              VALUES (%s,'RUB',true) RETURNING id""", (supplier,)).fetchone()["id"]
            version = conn.execute("""INSERT INTO fx.supplier_fx_profile_versions
              (profile_id,supplier_id,currency,revision,formula_type,effective_from,exposure_kind,digest,created_by)
              VALUES (%s,%s,'RUB',1,'IDENTITY',%s,'PURE_RUB',%s,'ci') RETURNING id""",
              (profile, supplier, history["observed_at"]-timedelta(days=1), "d"*64)).fetchone()["id"]
            conn.execute("INSERT INTO fx.supplier_fx_profile_current VALUES (%s,%s)", (profile, version))

            def inputs(run):
                return load_rub_procurement_inputs(conn, rub["id"], history["price_type"], run, history["id"])

            result = inputs(runs[0])
            self.assertEqual(result["amount"], Decimal("100000"))
            self.assertEqual(result["profile_version_id"], version)
            self.assertIsNone(inputs(runs[1]))
            conn.execute("UPDATE supplier_offer_prices SET amount=100001 WHERE id=%s", (result["price_id"],))
            self.assertIsNone(inputs(runs[0]))
            conn.execute("UPDATE supplier_offer_prices SET amount=100000 WHERE id=%s", (result["price_id"],))
            conn.execute("UPDATE fx.supplier_fx_profiles SET enabled=false WHERE id=%s", (profile,))
            self.assertIsNone(inputs(runs[0]))
        case.public("request")
