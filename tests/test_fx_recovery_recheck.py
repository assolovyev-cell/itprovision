"""RC01–RC12: синтетическая повторная диагностика без БД и активации."""
from dataclasses import asdict, replace
from datetime import timedelta, timezone
from decimal import Decimal
import unittest

from fx_controls import resolve_vector
from fx_recovery_batch_review import build_review
from fx_recovery_recheck import recheck_review
from tests.test_fx_controls import global_versions
from tests.test_fx_recovery_preview import NOW, example


class RecoveryRecheckTests(unittest.TestCase):
    def setUp(self):
        self.item = example()[0]
        self.previous = build_review([self.item], now=NOW)
        self.target = (42, "RUB")
        self.until = NOW + timedelta(minutes=10)

    def evaluate(self, inputs, **overrides):
        args = dict(targets=[self.target], now=NOW + timedelta(seconds=30),
                    review_until=self.until)
        return recheck_review(self.previous, inputs, **(args | overrides))

    def test_rc01_unchanged_new_clock(self):
        row, = self.evaluate([self.item]).rows
        self.assertEqual(row.status, "UNCHANGED_DIAGNOSTIC")
        self.assertEqual(row.reasons, ())
        self.assertEqual(row.changed_dependencies, ())
        self.assertNotEqual(row.original.preview.fence.preview_digest,
                            row.current.preview.fence.preview_digest)

    def test_rc02_receipt_version(self):
        item = replace(self.item, versions=(("receipt", "v2"), ("stock", "v2"), ("rule", "v3")))
        row, = self.evaluate([item]).rows
        self.assertEqual(row.status, "CHANGED_DIAGNOSTIC")
        self.assertIn("versions:receipt", row.changed_dependencies)
        self.assertIn("dependencies_digest", row.changed_dependencies)
        self.assertNotIn("candidate_price", row.changed_dependencies)

    def test_rc03_policy_and_context(self):
        versions = global_versions()
        versions[0] = replace(versions[0], revision=100)
        versions[2] = replace(versions[2], values=dict(versions[2].values, mode="MANUAL"))
        vector = resolve_vector(1, "USD", versions)
        item = replace(self.item, vector=vector, generation=3,
                       incident_epoch=2, activation_revision=4)
        row, = self.evaluate([item]).rows
        self.assertEqual(row.status, "CHANGED_DIAGNOSTIC")
        self.assertTrue({"vector_id", "generation", "incident_epoch", "activation_revision"}
                        <= set(row.changed_dependencies))

    def test_rc04_price_and_financial_snapshot(self):
        # Сравниваем два синтетических снимка; это не рабочий Pricing/допуск.
        item = replace(self.item, pricing=replace(self.item.pricing, retail=Decimal("1.72")))
        row, = self.evaluate([item]).rows
        self.assertEqual(row.original.candidate_price, Decimal("1.71"))
        self.assertEqual(row.current.candidate_price, Decimal("1.72"))
        self.assertIn("pricing", row.changed_dependencies)
        self.assertIn("candidate_price", row.changed_dependencies)
        self.assertEqual(row.status, "CHANGED_DIAGNOSTIC")

    def test_rc05_freshness_changes_without_new_data(self):
        row, = self.evaluate([self.item], now=NOW+timedelta(minutes=11),
                             review_until=NOW+timedelta(hours=1)).rows
        self.assertEqual(row.status, "CHANGED_DIAGNOSTIC")
        self.assertIn("diagnostic_status", row.changed_dependencies)
        self.assertNotIn("dependencies_digest", row.changed_dependencies)
        self.assertIn("current:stale_or_future:market", row.reasons)
        self.assertIn("current_preview_not_ready", row.reasons)

    def test_rc06_expiration_boundary(self):
        # 30 секунд не меняют актуальность рыночного снимка.
        end = NOW+timedelta(seconds=30)
        row, = self.evaluate([self.item], now=end, review_until=end).rows
        self.assertEqual(row.status, "EXPIRED_DIAGNOSTIC")
        self.assertEqual(row.reasons, ("review_expired",))
        self.assertEqual(row.changed_dependencies, ())

    def test_rc07_explicit_deadline_and_clock(self):
        for end, reason in [(None, "review_deadline_unconfirmed"),
                            (NOW, "invalid_review_deadline"),
                            (self.until.replace(tzinfo=None), "invalid_review_deadline")]:
            with self.subTest(reason=reason):
                row, = self.evaluate([self.item], review_until=end).rows
                self.assertEqual(row.status, "INCOMPLETE_DIAGNOSTIC")
                self.assertIn(reason, row.reasons)
        row, = self.evaluate([self.item], now=NOW-timedelta(seconds=1)).rows
        self.assertIn("evaluation_time_before_original", row.reasons)
        with self.assertRaisesRegex(ValueError, "timezone_required"):
            self.evaluate([self.item], now=NOW.replace(tzinfo=None))

    def test_rc08_missing_current(self):
        row, = self.evaluate([]).rows
        self.assertEqual(row.status, "MISSING_CURRENT")
        self.assertIn("missing_current_target", row.reasons)
        self.assertIsNone(row.current)

    def test_rc09_new_and_unknown_targets(self):
        result = self.evaluate([self.item, example(43)[0], example(44)[0]],
                               targets=[self.target, (43, "RUB"), (99, "RUB")])
        self.assertEqual([row.status for row in result.rows],
                         ["UNCHANGED_DIAGNOSTIC", "MISSING_ORIGINAL", "MISSING_ORIGINAL"])
        self.assertIsNotNone(result.rows[1].current)
        self.assertIsNone(result.rows[2].current)
        self.assertEqual(result.unrequested_targets, ((44, "RUB"),))

    def test_rc10_conflict_and_independent_rows(self):
        other = example(43)[0]
        self.previous = build_review([self.item, other, example(44)[0]], now=NOW)
        result = self.evaluate([self.item, replace(self.item, generation=3),
                                other, replace(example(44)[0], pricing=None), None],
                               targets=[self.target, (43, "RUB"), (44, "RUB")])
        self.assertEqual([row.status for row in result.rows],
                         ["UNAVAILABLE_DIAGNOSTIC", "UNCHANGED_DIAGNOSTIC", "CHANGED_DIAGNOSTIC"])
        self.assertIn("current:conflicting_target_snapshots", result.rows[0].reasons)
        self.assertIn("current:missing_pricing", result.rows[2].reasons)
        self.assertEqual(result.invalid_current_rows, 1)
        self.assertEqual(sum(dict(result.counts).values()), 3)

    def test_rc11_deterministic_selection(self):
        other = example(43)[0]
        self.previous = build_review([other, self.item], now=NOW)
        before = asdict(self.previous)
        first = self.evaluate([other, self.item], targets=[(43, "RUB"), self.target, self.target])
        second = self.evaluate([self.item, other], targets=[self.target, self.target, (43, "RUB")])
        self.assertEqual(first, second)
        self.assertEqual(first.requested_count, 3)
        self.assertEqual(len(first.rows), 2)
        self.assertEqual(asdict(self.previous), before)
        with self.assertRaisesRegex(ValueError, "invalid_selected_target"):
            self.evaluate([self.item], targets=[(0, "RUB")])

    def test_rc12_read_only_and_timezone(self):
        original = asdict(self.item)
        result = self.evaluate([self.item], now=NOW.astimezone(timezone.utc)+timedelta(seconds=30))
        row, = result.rows
        self.assertEqual(row.status, "UNCHANGED_DIAGNOSTIC")
        self.assertEqual(asdict(self.item), original)
        # Даже неизменный снимок остаётся только диагностическим.
        self.assertEqual(row.current.preview.conflicts(
            row.current.preview, staged_until=self.until, now=result.evaluated_at),
            ("admin_approval_required", "live_proof_missing"))
        self.assertEqual(self.evaluate([self.item], targets=[]).rows, ())
