"""MA01–MA08: конфликт GTIN только для правдоподобного кандидата."""
from decimal import Decimal
import unittest

from matching import ALGORITHM_VERSION, AUTO_THRESHOLD, MIN_MARGIN, REVIEW_THRESHOLD, evaluate_candidate


G1 = "4006381333931"
G2 = "4006381333924"
SOURCE = {"gtin": G1, "mpn": "AB-123", "brand": "Acme", "name": "Laser printer"}
CANDIDATE = {"gtin": G2, "mpn": "ZZ-999", "brand": "Other", "canonical_name": "Copper cable"}


class GtinConflictScopeTests(unittest.TestCase):
    def assert_conflict(self, source, candidate):
        score, features, method = evaluate_candidate(source, candidate)
        self.assertEqual(score, Decimal("0.90000"))
        self.assertEqual(method, "gtin_conflict_review")
        self.assertTrue(features["gtin_conflict"])
        self.assertLess(score, AUTO_THRESHOLD)

    def test_ma01_unrelated_valid_gtins(self):
        score, features, method = evaluate_candidate(SOURCE, CANDIDATE)
        self.assertLess(score, REVIEW_THRESHOLD)
        self.assertTrue(features["gtin_conflict"])
        self.assertEqual(method, "weak_similarity")

    def test_ma02_same_mpn_brand(self):
        self.assert_conflict(SOURCE, CANDIDATE | {"mpn": "AB123", "brand": "ACME"})

    def test_ma03_same_mpn_missing_or_conflicting_brand(self):
        for brand in (None, "Other"):
            with self.subTest(brand=brand):
                self.assert_conflict(SOURCE, CANDIDATE | {"mpn": "AB123", "brand": brand})

    def test_ma04_model_brand(self):
        self.assert_conflict(SOURCE, CANDIDATE | {"mpn": None, "model": "AB123", "brand": "ACME"})

    def test_ma05_name_review(self):
        for brand in (None, "ACME"):
            with self.subTest(brand=brand):
                self.assert_conflict(SOURCE, CANDIDATE | {"brand": brand, "canonical_name": "Laser printer"})

    def test_ma06_equal_gtin_conflicts_preserved(self):
        good = CANDIDATE | {"gtin": G1, "mpn": "AB123", "brand": "Acme"}
        self.assertEqual(evaluate_candidate(SOURCE, good)[0], Decimal("0.99500"))
        for changes in ({"brand": "Other"}, {"mpn": "ZZ-999"}):
            score, _, method = evaluate_candidate(SOURCE, good | changes)
            self.assertEqual(score, Decimal("0.90000"))
            self.assertEqual(method, "gtin_exact_identifier_conflict_review")

    def test_ma07_no_valid_gtin_unchanged(self):
        for gtin in (None, "invalid", "4006381333932"):
            with self.subTest(gtin=gtin):
                score, _, method = evaluate_candidate(SOURCE, CANDIDATE | {
                    "gtin": gtin, "mpn": "AB123", "brand": "ACME"})
                self.assertEqual((score, method), (Decimal("0.99000"), "mpn_brand_exact"))
        self.assertEqual((AUTO_THRESHOLD, REVIEW_THRESHOLD, MIN_MARGIN),
                         (Decimal("0.98000"), Decimal("0.85000"), Decimal("0.03000")))
        self.assertEqual(ALGORITHM_VERSION, "0.4.1")

    def test_ma08_unrelated_candidates_do_not_create_review(self):
        candidates = [CANDIDATE | {"mpn": f"ZZ-{i}", "canonical_name": "Copper cable"} for i in range(100)]
        self.assertTrue(all(evaluate_candidate(SOURCE, candidate)[0] < REVIEW_THRESHOLD
                            for candidate in candidates))
        candidates.append(CANDIDATE | {"mpn": "AB123", "brand": "ACME"})
        top = max((evaluate_candidate(SOURCE, item) for item in candidates), key=lambda x: x[0])
        self.assertEqual(top[2], "gtin_conflict_review")
        self.assertLess(top[0], AUTO_THRESHOLD)
        # Не вызывает run_matching или запись БД: проверяется оценка кандидатов.
