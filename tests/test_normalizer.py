"""Unit-тесты нормализации (релиз 0.7.0).

Модуль `normalizer` работает без внешних зависимостей: правила разбора чисел,
денег, дат, идентификаторов и наличия проверяются напрямую.
"""
import unittest

from decimal import Decimal

from normalizer import (NormalizationReport, clean_text, normalize_availability,
                        normalize_sku, parse_date, parse_decimal, parse_int, parse_money,
                        sku_key, title_key)


class TextTests(unittest.TestCase):
    def test_non_breaking_space_is_normalized(self):
        self.assertEqual(clean_text("2N\u00a0  IP Phone"), "2N IP Phone")

    def test_zero_width_characters_are_removed(self):
        self.assertEqual(clean_text("\u200bТелефон\u200c"), "Телефон")

    def test_empty_values_become_empty_string(self):
        self.assertEqual(clean_text(None), "")
        self.assertEqual(clean_text("   "), "")


class NumberTests(unittest.TestCase):
    def test_comma_is_decimal_separator(self):
        self.assertEqual(parse_decimal("1234,56"), Decimal("1234.56"))

    def test_three_digits_after_comma_are_thousands(self):
        self.assertEqual(parse_decimal("1,234"), Decimal("1234"))

    def test_four_digits_after_comma_keep_fraction(self):
        self.assertEqual(parse_decimal("85,1293"), Decimal("85.1293"))

    def test_space_is_thousands_separator(self):
        self.assertEqual(parse_decimal("1 234,56"), Decimal("1234.56"))

    def test_dot_fraction_is_kept(self):
        self.assertEqual(parse_decimal("948.41"), Decimal("948.41"))

    def test_garbage_is_none_not_zero(self):
        self.assertIsNone(parse_decimal("по запросу"))
        self.assertIsNone(parse_decimal(""))
        self.assertIsNone(parse_decimal(None))

    def test_negative_values_are_kept(self):
        self.assertEqual(parse_decimal("-12,50"), Decimal("-12.50"))

    def test_parse_int(self):
        self.assertEqual(parse_int("42"), 42)
        self.assertIsNone(parse_int("Приемка"))


class MoneyTests(unittest.TestCase):
    def test_money_with_currency(self):
        amount, currency = parse_money("1000,00 EUR")
        self.assertEqual(amount, Decimal("1000.00"))
        self.assertEqual(currency, "EUR")

    def test_money_without_currency(self):
        amount, currency = parse_money("80737.48")
        self.assertEqual(amount, Decimal("80737.48"))
        self.assertIsNone(currency)

    def test_unknown_currency_is_rejected(self):
        self.assertIsNone(parse_money("100,00 XYZ"))


class DateTests(unittest.TestCase):
    def test_russian_date(self):
        self.assertEqual(parse_date("27.12.2026"), "2026-12-27")

    def test_iso_date(self):
        self.assertEqual(parse_date("2026-08-20"), "2026-08-20")

    def test_text_is_not_a_date(self):
        self.assertIsNone(parse_date("Приемка"))


class IdentityTests(unittest.TestCase):
    def test_sku_key_drops_punctuation(self):
        self.assertEqual(sku_key("S2206-02 (2U12)"), "S2206022U12")

    def test_normalize_sku_uppercases(self):
        self.assertEqual(normalize_sku(" 2n1120102 "), "2N1120102")

    def test_title_key_lowercases_and_strips(self):
        self.assertEqual(title_key("H3C S9850-32H, L3"), "h3c s9850 32h l3")


class AvailabilityTests(unittest.TestCase):
    def test_russian_values(self):
        self.assertEqual(normalize_availability("есть"), "in_stock")
        self.assertEqual(normalize_availability("Резерв"), "reserved")
        self.assertEqual(normalize_availability("нет"), "out_of_stock")

    def test_unknown_value(self):
        self.assertEqual(normalize_availability("что-то"), "unknown")
        self.assertEqual(normalize_availability(""), "unknown")


class ReportTests(unittest.TestCase):
    def test_report_counts_skips(self):
        report = NormalizationReport(source="test")
        report.skip(7, "no_price", "ABC")
        report.count("products", 3)
        summary = report.summary()
        self.assertEqual(summary["skipped_count"], 1)
        self.assertEqual(summary["counters"]["products"], 3)
        self.assertEqual(report.skipped[0]["row"], 7)