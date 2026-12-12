"""RP01–RP10. Только синтетические данные, без соединений и записи."""
from dataclasses import asdict, replace
from datetime import timedelta as delta
from decimal import Decimal as D
import json
import unittest
from unittest.mock import patch

from finance_pricing import financial_decision, prepare_offer
from fx_controls import MarketObservation, convert_to_rub, resolve_vector
from fx_recovery_preview import PricingSnapshot, RecoveryInput, preview
from tests.test_finance_integration import COMPANY, ROW, RULE, NOW, offer, supplier
from tests.test_fx_controls import global_versions


def example(master=42):
    raw, rate = D("0.0149"), D("92.123450")
    amount, _ = convert_to_rub(raw, rate)
    profiles = {"company": COMPANY, "supplier:1": supplier("0.22")}
    rule = dict(RULE, markup_percent=D(25), min_margin_percent=D(5))
    candidate = replace(offer(), procurement_price=amount)
    with patch("finance_pricing.finance_schema_available", return_value=True), patch(
            "finance_pricing.active_profile", side_effect=lambda _, key, now: profiles[key]), patch(
            "pricing._rule_for", return_value=rule):
        decision, _ = financial_decision(None, master, [(ROW, candidate)], NOW)
    policies = global_versions()
    policies[2] = replace(policies[2], values=dict(policies[2].values, mode="MANUAL"))
    deadlines = (("price", delta(hours=24)), ("settlement", delta(hours=72)),
                 ("stock", delta(hours=3)), ("offer", delta(hours=12)), ("market", delta(minutes=15)))
    points = tuple(MarketObservation(str(age), "fixture", NOW-delta(minutes=age), D("92"))
                   for age in (55, 45, 35, 25, 15, 5))
    item = RecoveryInput(
        master, "RUB", 1, 1, "USD", "BLOCKED", 1, 2, 3, D("1.70"), D(19), D(92),
        raw, rate, PricingSnapshot.capture(master, decision), resolve_vector(1, "USD", policies),
        (("receipt", "v1"), ("stock", "v2"), ("rule", "v3")),
        tuple((name, points[-1].observed_at) for name, _ in deadlines), deadlines,
        points, ("fixture",), delta(minutes=12))
    return item, decision


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.item, self.decision = example()

    def run_case(self, **changes):
        return preview(replace(self.item, **changes), now=NOW)

    def test_rp01_repeat(self):
        self.assertEqual(self.run_case(), preview(example()[0], now=NOW))
        self.assertRegex(self.run_case().fence.preview_digest, "^[a-f0-9]{64}$")

    def test_rp02_real_pricing(self):
        result = self.run_case()
        self.assertEqual((result.rate, result.amount_rub, result.price),
                         (D("92.1234"), D("1.37"), D("1.71")))
        self.assertEqual(result.price, self.decision["retail"])
        self.assertEqual(json.loads(result.snapshot.pricing.report_json), self.decision["financial_report"])
        self.decision["financial_report"]["blocks"].append("blocked")
        with self.assertRaises(ValueError):
            PricingSnapshot.capture(42, self.decision)
        self.assertEqual(json.loads(result.snapshot.pricing.report_json)["blocks"], [])

    def test_direct_fx_remains_blocked(self):
        with patch("finance_pricing.reference_fx", return_value={"original_rate": "92.123450"}):
            _, blocks, _ = prepare_offer(None, ROW, offer(currency="USD"), COMPANY, supplier("0.22"), NOW)
        self.assertIn("fx_market_policy_not_confirmed", blocks)

    def test_rp03_missing(self):
        for changes in (dict(raw_amount=None), dict(raw_rate=None), dict(pricing=None),
                        dict(offer_id=2), dict(raw_amount=D("0.5")), dict(master_product_id=8)):
            result = self.run_case(**changes)
            self.assertEqual(result.status, "NO_CALCULATION")
            self.assertIsNone(result.price)

    def test_rp04_expiry(self):
        for name, ttl in self.item.deadlines:
            for stamp, reason in [(None, "missing:"), (NOW-ttl, "stale_or_future:"),
                                  (NOW+ttl, "stale_or_future:")]:
                with self.subTest(name=name, reason=reason):
                    stamps = dict(self.item.timestamps)
                    stamps[name] = stamp
                    result = self.run_case(timestamps=tuple(stamps.items()))
                    self.assertIn(reason+name, result.reasons)
                    self.assertEqual(result.status, "INCOMPLETE")

    def test_rp05_coverage(self):
        points = self.item.observations
        for changes, expected in [(dict(observations=points[-2:]), "insufficient_market_observations"),
                                  (dict(max_gap=None), "coverage_policy_unconfirmed"),
                                  (dict(observations=points[1:]), "market_coverage_gap")]:
            result = self.run_case(**changes)
            self.assertEqual(result.stability, expected)
            self.assertIn(expected, result.reasons)

    def test_rp06_unstable(self):
        points = self.item.observations
        result = self.run_case(observations=(replace(points[0], rate=D(94)), *points[1:]))
        self.assertEqual(result.stability, "unstable_market")
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertIn("rate_rise", self.run_case(anchor=D(80)).reasons)

    def test_rp07_read_only(self):
        before = asdict(self.item)
        result = self.run_case()
        self.assertEqual((result.status, result.reasons), ("PREVIEW_READY", ()))
        self.assertEqual(asdict(self.item), before)
        self.assertEqual(result.conflicts(result, staged_until=NOW+delta(minutes=1), now=NOW),
                         ("admin_approval_required", "live_proof_missing"))

    def test_rp08_version(self):
        first = self.run_case()
        for change in (dict(generation=3), dict(versions=(("receipt", "v2"),)),
                       dict(raw_rate=D("92.123449"))):
            other = self.run_case(**change)
            self.assertNotEqual(first.fence.preview_digest, other.fence.preview_digest)
            self.assertIn("recovery_fence_changed", first.conflicts(other, staged_until=NOW, now=NOW))

    def test_rp09_no_defaults(self):
        for change in (dict(deadlines=self.item.deadlines[1:]), dict(vector=None),
                       dict(versions=()), dict(source_currency="RUB"), dict(accepted_sources=())):
            self.assertNotEqual(self.run_case(**change).status, "PREVIEW_READY")

    def test_unrelated_vector_and_partial_expiry(self):
        other = resolve_vector(2, "USD", global_versions())
        result = self.run_case(vector=other, deadlines=self.item.deadlines[1:],
                               timestamps=tuple(dict(self.item.timestamps, stock=NOW-delta(days=1)).items()))
        self.assertIn("missing_or_mismatched_vector", result.reasons)
        self.assertIn("missing_deadline:price", result.reasons)
        self.assertIn("stale_or_future:stock", result.reasons)

    def test_rp10_independent(self):
        targets = (self.item, replace(example(43)[0], pricing=None), example(44)[0])
        results = [preview(item, now=NOW) for item in targets]
        self.assertEqual([p.fence.target[0] for p in results], [42, 43, 44])
        self.assertEqual([p.status for p in results], ["PREVIEW_READY", "NO_CALCULATION", "PREVIEW_READY"])
