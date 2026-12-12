"""BR01–BR12: синтетическая read-only регрессия группового предпросмотра."""
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
import unittest

from fx_recovery_batch_review import build_review
from fx_recovery_preview import preview
from tests.test_fx_recovery_preview import NOW, example


class BatchReviewTests(unittest.TestCase):
    def setUp(self):
        self.item = example()[0]

    def test_br01_deterministic(self):
        other = example(43)[0]
        self.assertEqual(build_review([self.item, other], now=NOW),
                         build_review([other, self.item], now=NOW))
        self.assertEqual(build_review([], now=NOW).rows, ())

    def test_br02_individual_statuses(self):
        items = [self.item, replace(example(43)[0], pricing=None),
                 replace(example(44)[0], max_gap=None)]
        result = build_review(items, now=NOW)
        self.assertEqual([row.status for row in result.rows],
                         ["PREVIEW_READY", "NO_CALCULATION", "INCOMPLETE"])
        self.assertEqual(dict(result.counts), {"PREVIEW_READY": 1, "NO_CALCULATION": 1, "INCOMPLETE": 1})
        self.assertIn("coverage_policy_unconfirmed", dict(result.reason_counts))

    def test_br03_identical_duplicate(self):
        result = build_review([self.item, self.item], now=NOW)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.requested_count, 2)
        self.assertEqual(result.rows[0].occurrences, 2)
        self.assertEqual(result.rows[0].status, "PREVIEW_READY")

    def test_br04_conflicting_duplicate(self):
        other = replace(self.item, generation=3)
        row, = build_review([self.item, other], now=NOW).rows
        self.assertEqual(row.status, "DUPLICATE_CONFLICT")
        self.assertEqual(len(row.snapshot_digests), 2)
        self.assertIsNone(row.candidate_price)
        self.assertIsNone(row.preview)

    def test_br05_difference(self):
        row, = build_review([self.item], now=NOW).rows
        self.assertEqual((row.previous_price, row.candidate_price, row.difference, row.difference_percent),
                         (Decimal("1.70"), Decimal("1.71"), Decimal("0.01"), Decimal("0.59")))
        for value in (Decimal(0), None):
            row, = build_review([replace(self.item, previous_price=value)], now=NOW).rows
            self.assertIsNone(row.difference_percent)

    def test_br06_bad_target_isolated(self):
        malformed = replace(example(43)[0], timestamps=(("market", "not-a-date"),))
        result = build_review([None, malformed, self.item], now=NOW)
        self.assertEqual(result.rows[0].status, "PREVIEW_READY")
        self.assertEqual(result.rows[1].status, "NO_CALCULATION")
        self.assertEqual(result.rows[2].status, "INVALID_INPUT")

    def test_br07_time_and_order(self):
        first = preview(self.item, now=NOW)
        reordered = replace(self.item, versions=tuple(reversed(self.item.versions)),
                            observations=tuple(reversed(self.item.observations)),
                            timestamps=tuple(reversed(self.item.timestamps)))
        later = preview(reordered, now=NOW+timedelta(seconds=30))
        self.assertTrue(first.same_dependencies(later))
        self.assertNotEqual(first.fence.preview_digest, later.fence.preview_digest)
        expired = preview(self.item, now=NOW+timedelta(hours=1))
        self.assertTrue(first.same_dependencies(expired))
        self.assertEqual(expired.status, "INCOMPLETE")

    def test_br08_dependency_changed(self):
        first = preview(self.item, now=NOW)
        other = preview(replace(self.item, versions=(("receipt", "v2"), ("stock", "v2"), ("rule", "v3"))), now=NOW)
        self.assertFalse(first.same_dependencies(other))
        # Исходное представление raw не теряется.
        other = preview(replace(self.item, raw_rate=Decimal("92.1234500")), now=NOW)
        self.assertFalse(first.same_dependencies(other))

    def test_br09_anchor_diagnostic(self):
        result = preview(replace(self.item, anchor=Decimal("80")), now=NOW)
        self.assertEqual(result.stability, "stability_confirmed")
        self.assertIn("rate_rise", result.incident_reasons)
        self.assertIn("recovery_criteria_unconfirmed", result.reasons)
        self.assertEqual(result.status, "INCOMPLETE")

    def test_br10_validation(self):
        for changes, reason in [
            ({"risk_state": "UNKNOWN"}, "invalid_risk_state"),
            ({"risk_state": "NORMAL"}, "not_recovery_context"),
            ({"versions": (("receipt", "v1"),)}, "missing_fixture_version:stock"),
            ({"generation": -1}, "invalid:generation"),
            ({"raw_amount": Decimal("NaN")}, "invalid:raw_amount"),
        ]:
            with self.subTest(reason=reason):
                result = preview(replace(self.item, **changes), now=NOW)
                self.assertNotEqual(result.status, "PREVIEW_READY")
                self.assertIn(reason, result.reasons)

    def test_br11_selection_read_only(self):
        before = asdict(self.item)
        report = build_review([self.item, replace(example(43)[0], pricing=None)], now=NOW)
        selected = report.select([(42, "RUB"), (99, "RUB")])
        self.assertEqual([row.target for row in selected.rows], [(42, "RUB")])
        self.assertEqual(selected.unknown_targets, ((99, "RUB"),))
        self.assertEqual(asdict(self.item), before)
        self.assertEqual(len(report.rows), 2)

    def test_br12_existing_pricing_snapshot(self):
        row, = build_review([self.item], now=NOW).rows
        self.assertEqual(row.candidate_price, self.item.pricing.retail)
        self.assertEqual(row.preview.snapshot.pricing, self.item.pricing)
        self.assertEqual(row.preview.rate, Decimal("92.1234"))
        self.assertEqual(row.preview.amount_rub, Decimal("1.37"))
        self.assertEqual(row.preview.conflicts(row.preview, staged_until=NOW+timedelta(minutes=1), now=NOW),
                         ("admin_approval_required", "live_proof_missing"))
