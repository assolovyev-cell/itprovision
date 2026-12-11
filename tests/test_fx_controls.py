from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import unittest

from fx_controls import (PolicyVersion, MarketObservation, calculation_rate, convert_to_rub,
                         resolve_vector, expired_evidence, emergency_reasons, recovery_stability,
                         RecoveryFence, recovery_conflicts)
from pricing import _load_candidates
from creatium_connector import _eligible_offers_bulk
from tests.test_audit8_com_integration import Rows, raw, NOW

GLOBAL = {
    "risk": dict(rise_percent=3, drop_pp=3, drop_relative=20, settlement_ttl_seconds=259200),
    "notification": dict(fall_notify_percent=10),
    "recalculation": dict(auto_enabled=True, mode="ANY_CHANGE", rise_trigger_percent="0.5",
                          fall_trigger_percent="0.5", delay_seconds=300, interval_seconds=900,
                          batch_size=250, max_attempts=3, max_wait_seconds=1800),
    "poll.CBR": dict(interval_seconds=3600),
    "poll.MARKET": dict(interval_seconds=300),
    "poll.SUPPLIER": dict(interval_seconds=900),
}


def global_versions():
    return [PolicyVersion(None, None, family, i, values) for i, (family, values) in enumerate(GLOBAL.items(), 1)]


class FXControlsTests(unittest.TestCase):
    def test_rounding_once_and_preserving_original(self):
        original = "92.1234500000000000000000000"
        self.assertEqual(calculation_rate(original), D("92.1234"))
        amount, rate = convert_to_rub(D("0.0149"), original)
        self.assertEqual((amount, rate), (D("1.37"), D("92.1234")))
        with self.assertRaises(ValueError):
            calculation_rate("0.00005")

    def test_24_slots_field_inheritance_missing_and_duplicate(self):
        base = global_versions()
        c = PolicyVersion(None, "USD", "risk", 9, {"rise_percent": 4, "drop_pp": 2})
        s = PolicyVersion(4, None, "risk", 10, {"rise_percent": None, "drop_pp": 4})
        pair = PolicyVersion(4, "USD", "risk", 11, {"rise_percent": 5})
        vector = resolve_vector(4, "USD", [*base, c, s, pair])
        self.assertEqual(len(vector.members), 24)
        self.assertEqual(dict(dict(vector.values)["risk"])["rise_percent"], D(5))
        self.assertEqual(dict(dict(vector.origins)["risk"])["drop_pp"], ((4, None), 10))
        self.assertEqual(sum(slot[2] is None for slot in vector.members), 15)
        self.assertNotEqual(resolve_vector(4, "USD", [*base, c, s,
            PolicyVersion(4, "USD", "risk", 12, pair.values)]).diagnostic_digest, vector.diagnostic_digest)
        for invalid in (base[:-1], [*base, pair, pair], [*base, PolicyVersion(5, "USD", "risk", 13, {})],
                        [*base, PolicyVersion(4, "USD", "risk", 13, {"settlement_ttl_seconds": 259201})]):
            with self.assertRaises(ValueError):
                resolve_vector(4, "USD", invalid)

    def test_risk_shock_and_pure_decrease_different(self):
        data = dict(anchor=D(100), old_margin=D(20), new_margin=D(20), minimum_margin=D(10),
                    risk_policy=GLOBAL["risk"])
        self.assertEqual(emergency_reasons(current=D(103), **data), ())
        self.assertEqual(emergency_reasons(current=D("103.001"), **data), ("rate_rise",))
        self.assertEqual(emergency_reasons(current=D(90), **data), ())
        self.assertIn("minimum_margin", emergency_reasons(current=D(99), **(data | {"new_margin": D(9)})))

    def test_independent_expiry_on_weekend(self):
        sunday = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        limits = dict(price=timedelta(hours=24), settlement=timedelta(hours=72), stock=timedelta(hours=12),
                      offer=timedelta(hours=24), market=timedelta(minutes=15))
        stamps = dict(price=sunday-timedelta(hours=26), settlement=sunday-timedelta(hours=49),
                      stock=sunday-timedelta(hours=11), offer=sunday-timedelta(hours=25))
        self.assertEqual(expired_evidence(timestamps=stamps, deadlines=limits, now=sunday),
                         ("price", "offer", "market"))
        limits["price"] = timedelta(hours=48)
        self.assertEqual(expired_evidence(timestamps=stamps, deadlines=limits, now=sunday), ("offer", "market"))

    def test_market_coverage_source_unavailable_and_shock(self):
        points = [MarketObservation(str(i), "synthetic", NOW-timedelta(minutes=i), D("99.9"))
                  for i in (5, 15, 25, 35, 45, 55)]
        settings = dict(now=NOW, accepted_sources={"synthetic"}, max_gap=timedelta(minutes=15))
        self.assertEqual(recovery_stability(points, **settings), "stability_confirmed")
        self.assertEqual(recovery_stability(points, **(settings | {"accepted_sources": set()})),
                         "insufficient_market_observations")
        self.assertEqual(recovery_stability(points[2:], **settings), "insufficient_market_observations")
        self.assertEqual(recovery_stability(points[::2], **settings), "market_coverage_gap")
        shock = MarketObservation("shock", "synthetic", NOW, D(104))
        self.assertEqual(recovery_stability([*points, shock], **settings), "unstable_market")
        self.assertEqual(recovery_stability(points, **(settings | {"max_gap": None})),
                         "coverage_policy_unconfirmed")

    def test_zero_rating_never_enters_selection(self):
        rejected = raw(1, reliability_score=D(0), master_product_id=8)
        supported = raw(2, reliability_score=D("0.5"), master_product_id=8)
        candidates, _ = _load_candidates(Rows([rejected, supported]), 8, NOW)
        self.assertEqual([o.offer_id for o in candidates], [2])
        rows = _eligible_offers_bulk(Rows([rejected, supported]), [8], NOW)
        self.assertEqual([o["offer_id"] for o in rows[8]], [2])


    def test_staged_recovery_invalidated_by_any_concurrent_dependency_change(self):
        fence = RecoveryFence((4, "RUB"), 1, 2, "vector-a", 3, "preview-a", "deps-a")
        args = dict(staged_until=NOW + timedelta(minutes=5), now=NOW, admin_authorized=True, live_proof=True)
        self.assertEqual(recovery_conflicts(fence, fence, **args), ())
        changes = dict(incident_epoch=2, generation=3, vector_id="vector-b", activation_revision=4,
                       preview_digest="preview-b", dependencies_digest="deps-b", target=(5, "RUB"))
        for key, value in changes.items():
            current = replace(fence, **{key: value})
            self.assertEqual(recovery_conflicts(fence, current, **args), ("recovery_fence_changed",))
        self.assertEqual(recovery_conflicts(fence, fence, **(args | {"admin_authorized": False,
            "now": args["staged_until"], "live_proof": False})),
            ("admin_approval_required", "preview_expired", "live_proof_missing"))
