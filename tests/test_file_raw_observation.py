"""FR01–FR12: исходные наблюдения, не рабочее сохранение или допуск."""
from dataclasses import asdict
from decimal import Decimal as D
from hashlib import sha256
import unittest

from adapters.mapped_price import preview, preview_report
from file_raw_observation import extract_raw_observations
from fx_controls import convert_to_rub
from import_file_reader import TypedRow, read_source, table_rows
from tests.test_file_import_extended import (
    HEADER, ROW, csv_bytes, field, literal, profile, row, xls_bytes, xlsx_bytes, xml_bytes,
)


class FileRawObservationTests(unittest.TestCase):
    def extract(self, raw, spec):
        return extract_raw_observations(raw, spec, supplier="fixture", city="Москва")

    def only(self, raw, spec):
        report = self.extract(raw, spec)
        self.assertEqual(report.issues, (), report.issues)
        self.assertEqual(len(report.observations), 1)
        return report.observations[0]

    def test_fr01_csv_utf8_cp1251(self):
        for encoding in ("utf-8", "utf-8-sig", "cp1251"):
            raw = csv_bytes([row(buy="100.125000000001")], encoding=encoding)
            item = self.only(raw, profile(encoding=encoding))
            self.assertEqual(item.identifier.raw, "00017")
            self.assertEqual(item.amount_field.origin, "CSV_TEXT")
            self.assertEqual(item.amount_field.column, HEADER.index("buy")+1)
            self.assertEqual(item.amount_field.raw, "100.125000000001")
            self.assertEqual(item.amount, D("100.125000000001"))
            self.assertTrue(item.amount_domain_valid)
            self.assertFalse(item.legacy_amount_compatible)

    def test_fr02_xlsx_text_vs_numeric(self):
        exact = "100.125000000000000000001"
        report = self.extract(xlsx_bytes([row(sku="TEXT", buy=exact),
                                         row(sku=17, buy=D(exact))]), profile("xlsx"))
        self.assertEqual(report.issues, ())
        text, numeric = report.observations
        self.assertEqual(text.amount_field.origin, "WORKBOOK_TEXT_READBACK")
        self.assertEqual(text.amount.as_tuple(), D(exact).as_tuple())
        self.assertEqual(numeric.amount_field.origin, "WORKBOOK_NUMERIC_READBACK")
        self.assertIn("amount_numeric_readback", numeric.reasons)
        self.assertIn("id_numeric_readback", numeric.reasons)
        self.assertNotEqual(numeric.amount, D(exact))
        self.assertEqual(numeric.identifier.raw, "17")

    def test_fr03_xls_biff2_text(self):
        item = self.only(xls_bytes(), profile("xls"))
        self.assertEqual(item.amount_field.origin, "WORKBOOK_TEXT_READBACK")
        self.assertEqual(item.amount_field.raw, "100.12")
        self.assertEqual(item.amount, D("100.12"))

    def test_fr04_xml_root_currency_and_rate_collection(self):
        spec = profile("xml", prices={"order": {"amount": field("buy"),
                       "currency": field("@currency", root=True)}},
                       rates={"collection": "rates/rate", "currency": field("@code"),
                              "rate": field("@value")})
        item = self.only(xml_bytes("xml"), spec)
        self.assertEqual(item.currency, "USD")
        self.assertEqual(item.currency_field.selector, "root:@currency")
        self.assertEqual(item.rate_field.origin, "XML_RATE_COLLECTION")
        self.assertEqual(item.rate_field.raw, "92.123450000000000000001")
        self.assertEqual(item.original_rate, D("92.123450000000000000001"))

    def test_fr05_yml(self):
        spec = profile("yml", rates={"collection": "rates/rate", "currency": field("@code"),
                                    "rate": field("@value")})
        item = self.only(xml_bytes("yml"), spec)
        self.assertEqual(item.amount_field.origin, "XML_TEXT")
        self.assertEqual(item.amount, D("100.12"))
        self.assertEqual(item.original_rate, D("92.123450000000000000001"))
        self.assertEqual(item.rate_field.selector, "rates/rate:USD:@value")

    def test_fr06_precision_and_trailing_zeros(self):
        for scale in (12, 13, 21, 60):
            exact = "100.125" + "0"*(scale-4) + "1"
            item = self.only(csv_bytes([row(buy=exact)]), profile())
            self.assertEqual(item.amount.as_tuple(), D(exact).as_tuple())
            self.assertTrue(item.amount_domain_valid)
            self.assertFalse(item.legacy_amount_compatible)
        exact = "100.125000000000"
        item = self.only(csv_bytes([row(buy=exact)]), profile())
        self.assertEqual(item.amount.as_tuple(), D(exact).as_tuple())
        self.assertTrue(item.legacy_amount_compatible)

    def test_fr07_invalid_values_remain_observations(self):
        for raw in ("100.125" + "0"*57 + "1", "0", "-1", "по запросу", ""):
            with self.subTest(raw=raw):
                item = self.only(csv_bytes([row(buy=raw)]), profile())
                self.assertEqual(item.amount_field.raw, raw)
                self.assertFalse(item.amount_domain_valid)
                self.assertTrue(any(reason in item.reasons for reason in
                                    ("amount_outside_fx_domain", "invalid_amount", "missing_amount")))

    def test_fr08_rate_and_conversion_reuse(self):
        item = self.only(csv_bytes([row(buy="0.0149", currency="USD", rate="92.123450000")]), profile())
        self.assertEqual(item.original_rate.as_tuple(), D("92.123450000").as_tuple())
        self.assertEqual(item.diagnostic_calculation_rate, D("92.1234"))
        self.assertEqual(convert_to_rub(item.amount, item.original_rate), (D("1.37"), D("92.1234")))
        numeric = self.only(xlsx_bytes([row(currency="USD", rate=92)]), profile("xlsx"))
        self.assertIn("rate_numeric_readback", numeric.reasons)
        self.assertIsNone(numeric.diagnostic_calculation_rate)

    def test_fr09_missing_conflicting_currency_rate(self):
        item = self.only(csv_bytes([row(currency="USD", rate="")]), profile())
        self.assertEqual(item.currency, "USD")
        self.assertIn("missing_rate", item.reasons)
        self.assertIsNone(item.original_rate)
        item = self.only(csv_bytes([row(currency="", rate="")]), profile())
        self.assertIn("missing_currency", item.reasons)
        item = self.only(csv_bytes([row(buy="100.12 EUR", currency="USD")]), profile())
        self.assertIsNone(item.currency)
        self.assertIn("currency_conflict", item.reasons)
        item = self.only(csv_bytes([row(currency="USD", rate="0")]), profile())
        self.assertIn("rate_outside_fx_domain", item.reasons)

    def test_fr10_locale_and_literal(self):
        raw = csv_bytes([row(buy="1,234", currency="USD", rate="1,234")])
        item = self.only(raw, profile(decimal_separator=None))
        self.assertIsNone(item.amount)
        self.assertIsNone(item.original_rate)
        self.assertIn("amount_decimal_separator_unconfirmed", item.reasons)
        self.assertIn("rate_decimal_separator_unconfirmed", item.reasons)
        item = self.only(raw, profile(decimal_separator=","))
        self.assertEqual((item.amount, item.original_rate), (D("1.234"), D("1.234")))
        spec = profile(prices={"order": {"amount": field("buy"),
                        "currency": literal("USD"), "rate": literal("92.12345")}})
        item = self.only(csv_bytes([ROW]), spec)
        self.assertEqual(item.rate_field.origin, "PROFILE_LITERAL")
        self.assertIn("rate_profile_literal", item.reasons)
        self.assertIn("currency_profile_literal", item.reasons)

    def test_fr11_file_profile_identity_duplicates_count(self):
        raw = csv_bytes([ROW, row(buy="100.125000000001")])
        spec = profile(snapshot=True, expected_count=3)
        report = self.extract(raw, spec)
        self.assertEqual(report.file_sha256, sha256(raw).hexdigest())
        self.assertEqual(report.rows, 2)
        self.assertEqual(report.duplicate_ids, ("00017",))
        self.assertEqual([item.row for item in report.observations], [2, 3])
        self.assertEqual({issue.reason for issue in report.issues}, {"row_count_mismatch", "duplicate_id"})
        self.assertEqual(report, self.extract(raw, spec))
        changed = self.extract(raw, profile(snapshot=True, expected_count=2))
        self.assertNotEqual(report.profile_sha256, changed.profile_sha256)
        self.assertEqual(report.file_sha256, changed.file_sha256)

    def test_fr12_legacy_reader_unchanged(self):
        raw = csv_bytes([row(buy="100.125000000001")])
        spec = profile()
        before = asdict(preview(raw, spec, "fixture", "Москва"))
        observed = self.extract(raw, spec)
        self.assertEqual(len(observed.observations), 1)
        self.assertEqual(before, asdict(preview(raw, spec, "fixture", "Москва")))
        self.assertFalse(preview_report(preview(raw, spec, "fixture", "Москва"))["can_import"])
        _, ordinary = read_source(raw, spec)
        _, typed = read_source(raw, spec, include_cell_types=True)
        a, b = list(ordinary), list(typed)
        self.assertEqual(a, b)
        self.assertIs(type(a[0][1]), dict)
        self.assertIsInstance(b[0][1], TypedRow)
        self.assertEqual(len(next(table_rows(raw, spec))), 2)
        self.assertEqual(len(next(table_rows(raw, spec, include_cell_types=True))), 3)
