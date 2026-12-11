import sys
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from matching import valid_gtin, evaluate_candidate


class MatchingTests(unittest.TestCase):
    def test_gtin_checksum(self):
        self.assertTrue(valid_gtin("4006381333931"))
        self.assertFalse(valid_gtin("4006381333932"))
        self.assertFalse(valid_gtin("12345"))

    def test_exact_mpn_and_brand_auto_confidence(self):
        score, features, method = evaluate_candidate(
            {"gtin": None, "mpn": "AB-123", "brand": "Acme", "name": "Device"},
            {"gtin": None, "mpn": "ab123", "brand": "ACME", "canonical_name": "Device"})
        self.assertGreaterEqual(score, 0.98)
        self.assertEqual(method, "mpn_brand_exact")
        self.assertTrue(features["mpn_equal"] and features["brand_equal"])

    def test_name_alone_never_auto_matches(self):
        score, _, method = evaluate_candidate(
            {"mpn": None, "brand": None, "name": "Professional network switch 24 ports"},
            {"mpn": None, "brand": None, "canonical_name": "Professional network switch 24 ports"})
        self.assertLess(score, 0.98)
        self.assertEqual(method, "name_similarity_review")

    def test_brand_conflict_with_exact_gtin_requires_review(self):
        score, _, method = evaluate_candidate(
            {"gtin": "4006381333931", "mpn": "A1", "brand": "Brand A"},
            {"gtin": "4006381333931", "mpn": "A1", "brand": "Brand B", "canonical_name": "Product"})
        self.assertGreaterEqual(score, 0.85)
        self.assertLess(score, 0.98)
        self.assertEqual(method, "gtin_exact_identifier_conflict_review")

    def test_different_valid_gtin_is_review_conflict(self):
        score, _, method = evaluate_candidate(
            {"gtin": "4006381333931", "mpn": "A1", "brand": "Brand A"},
            {"gtin": "4006381333924", "mpn": "A1", "brand": "Brand A", "canonical_name": "Product"})
        self.assertGreaterEqual(score, 0.85)
        self.assertLess(score, 0.98)
        self.assertEqual(method, "gtin_conflict_review")

if __name__ == "__main__":
    unittest.main()
