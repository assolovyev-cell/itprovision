"""FQ01–FQ20: синтетические файлы; фактический контракт чтения, не допуск цены."""
import csv
from decimal import Decimal
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from adapters.mapped_price import MappedPriceAdapter, mapped_decimal, preview, preview_report
from fx_controls import exchange_decimal
from import_file_reader import table_rows
from import_profile import ImportProfile


D = Decimal
HEADER = ("sku", "name", "brand", "mpn", "gtin", "category", "unit", "buy",
          "currency", "rate", "warehouse", "reserve", "transit")
ROW = ("00017", "Тестовый сервер; Demo", "Fixture", "MPN-17", "0001234567890",
       "IT/Servers/Rack", "шт", "100.12", "RUB", "", "2", "3", "4")


def field(name, *, root=False):
    return {"field": name, "root": root}


def literal(value):
    return {"literal": value}


def row(**overrides):
    return tuple((dict(zip(HEADER, ROW)) | overrides)[key] for key in HEADER)


def profile(kind="csv", **overrides):
    settings = dict(
        version="fq-fixture-1", file_name=f"sample.{kind}", format=kind,
        decimal_separator=".", fields={key: field(column) for key, column in (
            ("id", "sku"), ("name", "name"), ("brand", "brand"), ("mpn", "mpn"),
            ("gtin", "gtin"), ("category", "category"), ("unit", "unit"))},
        prices={"order": {"amount": field("buy"), "currency": field("currency"),
                          "rate": field("rate")}},
        stocks=[{"value": field("warehouse"), "location": literal("main"),
                 "symbols": {"+": ["available", "minimal"], "?": ["unknown", None],
                             "-": ["absent", None]}},
                {"value": field("reserve"), "location": literal("reserved"), "kind": "reserved"},
                {"value": field("transit"), "location": literal("incoming"), "kind": "transit"}],
    )
    if kind in ("xml", "yml"):
        settings.update(root_tag="erp" if kind == "xml" else "yml_catalog", rows="items/item")
    return ImportProfile.model_validate(settings | overrides)


def csv_bytes(rows, *, encoding="utf-8", prefix=(), header=HEADER, between=()):
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerows(prefix)
    writer.writerow(header)
    writer.writerows(between)
    writer.writerows(rows)
    return output.getvalue().encode(encoding)


def xlsx_bytes(rows):
    from openpyxl import Workbook
    book = Workbook()
    book.active.title = "Fixture"
    book.active.append(HEADER)
    for values in rows:
        book.active.append(values)
    target = BytesIO()
    book.save(target)
    book.close()
    return target.getvalue()


def xls_bytes():
    """Минимальный настоящий BIFF2 worksheet, без новой зависимости writer.

    ASCII label cells: отдельный XLS-вход, не XLSX с переименованным расширением.
    """
    def record(code, data=b""):
        return struct.pack("<HH", code, len(data)) + data

    result = [record(0x0009, struct.pack("<HH", 0x0002, 0x0010))]
    values = (HEADER, row(name="Fixture server", unit=""))
    for i, cells in enumerate(values):
        for j, value in enumerate(cells):
            if value:
                encoded = value.encode("ascii")
                result.append(record(0x0004, struct.pack("<HH", i, j) + b"\0\0\0"
                                     + bytes([len(encoded)]) + encoded))
    result.append(record(0x000A))
    return b"".join(result)


def xml_bytes(kind):
    from xml.etree.ElementTree import Element, SubElement, tostring
    root = Element("erp" if kind == "xml" else "yml_catalog", {"currency": "USD"})
    rates = SubElement(root, "rates")
    SubElement(rates, "rate", {"code": "USD", "value": "92.123450000000000000001"})
    items = SubElement(root, "items")
    item = SubElement(items, "item")
    for key, value in zip(HEADER, row(currency="USD")):
        SubElement(item, key).text = value
    return tostring(root, encoding="utf-8", xml_declaration=True)


class ExtendedFileImportTests(unittest.TestCase):
    def read(self, raw, spec):
        return preview(raw, spec, "fixture", "Москва")

    def only(self, batch, key="00017"):
        self.assertEqual(batch.issues, [], batch.issues)
        self.assertTrue(preview_report(batch)["can_import"])
        self.assertEqual(set(batch.offers), {key})
        return batch.offers[key]

    def test_fq01_utf8_bom_csv(self):
        for encoding in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                result = self.read(csv_bytes([ROW], encoding=encoding), profile())
                offer = self.only(result)
                self.assertEqual(offer.product.name, ROW[1])
                self.assertEqual(offer.prices[0].amount, D("100.12"))

    def test_fq02_cp1251(self):
        result = self.read(csv_bytes([ROW], encoding="cp1251"), profile(encoding="cp1251"))
        self.assertEqual(self.only(result).product.name, ROW[1])
        self.assertEqual(result.evidence["00017"]["raw_id"], "00017")

    def test_fq03_real_xls(self):
        result = self.read(xls_bytes(), profile("xls"))
        offer = self.only(result)
        self.assertEqual(offer.product.name, "Fixture server")
        self.assertEqual(offer.prices[0].amount, D("100.12"))

    def test_fq04_real_xlsx(self):
        result = self.read(xlsx_bytes([ROW]), profile("xlsx", sheet="Fixture"))
        offer = self.only(result)
        self.assertEqual(offer.product.name, ROW[1])
        self.assertEqual(offer.prices[0].amount, D("100.12"))

    def test_fq05_xml_root_currency_and_raw_rate(self):
        spec = profile("xml", prices={"order": {"amount": field("buy"),
                       "currency": field("@currency", root=True)}},
                       rates={"collection": "rates/rate", "currency": field("@code"),
                              "rate": field("@value")})
        result = self.read(xml_bytes("xml"), spec)
        price = self.only(result).prices[0]
        self.assertEqual((price.amount, price.currency), (D("100.12"), "USD"))
        self.assertEqual(result.evidence["00017"]["prices"]["order"]["rate"]["raw"],
                         "92.123450000000000000001")

    def test_fq06_yml_source_values(self):
        spec = profile("yml", rates={"collection": "rates/rate", "currency": field("@code"),
                                    "rate": field("@value")})
        result = self.read(xml_bytes("yml"), spec)
        self.assertEqual(self.only(result).prices[0].currency, "USD")
        self.assertEqual(result.evidence["00017"]["prices"]["order"]["rate"]["value"],
                         "92.123450000000000000001")

    def test_fq07_header_data_start_and_blanks(self):
        raw = csv_bytes([(), ROW, ()], prefix=[("Примечание",), ()],
                        between=[("Не строка товара",)])
        result = self.read(raw, profile(header_row=3, data_start=5, expected_count=1))
        self.only(result)
        self.assertEqual(result.rows, 1)

    def test_fq08_identifier_text_vs_numeric(self):
        self.only(self.read(xlsx_bytes([ROW]), profile("xlsx")))
        numeric = self.read(xlsx_bytes([row(sku=17)]), profile("xlsx"))
        self.only(numeric, "17")
        self.assertNotIn("00017", numeric.offers)
        self.assertEqual(numeric.evidence["17"]["raw_id"], "17")

    def test_fq09_explicit_decimal_separator(self):
        for sep, text in ((".", "100.125"), (",", "100,125")):
            with self.subTest(sep=sep):
                result = self.read(csv_bytes([row(buy=text)]), profile(decimal_separator=sep))
                self.assertEqual(self.only(result).prices[0].amount, D("100.125"))

    def test_fq10_grouping_and_ambiguous_comma(self):
        for sep, raw in ((".", "1,234.56"), (",", "1.234,56"), (",", "1 234,56")):
            result = self.read(csv_bytes([row(buy=raw)]), profile(decimal_separator=sep))
            self.assertEqual(self.only(result).prices[0].amount, D("1234.56"))
        self.assertEqual(mapped_decimal("1,234", None), D("1234"))
        self.assertEqual(mapped_decimal("1,234", ","), D("1.234"))

    def test_fq11_raw_precision_contract_gap(self):
        for text in ("100.12", "100.125", "100.125001", "100.125000000000"):
            with self.subTest(accepted=text):
                self.assertEqual(mapped_decimal(text, "."), D(text))
                result = self.read(csv_bytes([row(buy=text)]), profile())
                self.assertEqual(self.only(result).prices[0].amount, D(text))
                self.assertEqual(result.evidence["00017"]["prices"]["order"]["raw"], text)
        for scale in (12, 13, 21, 60, 61):
            text = "100.125" + "0" * (scale-4) + "1"
            with self.subTest(scale=scale):
                self.assertEqual(mapped_decimal(text, ".").as_tuple(), D(text).as_tuple())
                result = self.read(csv_bytes([row(buy=text)]), profile())
                self.assertFalse(result.offers)
                self.assertTrue(any(i["field"] == "prices.order.amount" and
                                    i["reason"] == "invalid_number_or_precision"
                                    for i in result.issues))
                if scale <= 60:
                    self.assertEqual(exchange_decimal(text).as_tuple(), D(text).as_tuple())
                else:
                    with self.assertRaises(ValueError):
                        exchange_decimal(text)
        # 6 знаков — числовая точность, не запрет длинной записи с конечными нулями.
        # Это характеристика legacy path, а не утверждение нового контракта.

    def test_fq12_excel_numeric_precision_limit(self):
        text = "100.125000000000000000001"
        raw = xlsx_bytes([row(sku="TEXT", buy=text), row(sku="NUMBER", buy=D(text))])
        spec = profile("xlsx")
        rows = list(table_rows(raw, spec))
        index = HEADER.index("buy")
        self.assertEqual(rows[1][1][index], text)
        self.assertNotEqual(D(rows[2][1][index]), D(text))
        result = self.read(raw, spec)
        self.assertNotIn("TEXT", result.offers)
        self.assertIn("NUMBER", result.offers)
        self.assertNotEqual(result.offers["NUMBER"].prices[0].amount, D(text))
        self.assertFalse(preview_report(result)["can_import"])

    def test_fq13_zero_negative_missing_price(self):
        zero = self.read(csv_bytes([row(buy="0")]), profile())
        self.assertEqual(self.only(zero).prices[0].amount, D(0))
        negative = self.read(csv_bytes([row(buy="-0.01")]), profile())
        self.assertFalse(negative.offers)
        self.assertTrue(any(i["reason"] == "invalid_number_or_precision" for i in negative.issues))
        empty = self.read(csv_bytes([row(buy="")]), profile())
        self.assertEqual(self.only(empty).prices, ())
        # Ноль в preview не равен финансово допустимой цене.

    def test_fq14_missing_rate_keeps_source_currency(self):
        result = self.read(csv_bytes([row(currency="USD", rate="")]), profile())
        self.assertEqual(self.only(result).prices[0].currency, "USD")
        self.assertIsNone(result.evidence["00017"]["prices"]["order"]["rate"])
        self.assertEqual(result.evidence["00017"]["prices"]["order"]["source_amount"], "100.12")

    def test_fq15_exact_fractional_lower_bound(self):
        for value, qty, lower in (("2", D(2), False), ("2.25", D("2.25"), False),
                                  (">3", D(3), True)):
            result = self.read(csv_bytes([row(unit="м", warehouse=value)]), profile())
            stock = self.only(result).stock[0]
            self.assertEqual(stock.quantity, qty)
            self.assertEqual(stock.quantity_is_lower_bound, lower)
            self.assertEqual(stock.availability.quantity_kind, "lower_bound" if lower else "exact")

    def test_fq16_supplier_column_dictionary(self):
        for value, expected in (("+", "available"), ("?", "unknown"), ("-", "absent"),
                                ("", "unknown")):
            result = self.read(csv_bytes([row(warehouse=value)]), profile())
            signal = self.only(result).stock[0].availability
            self.assertEqual(signal.status, expected)
            self.assertIsNone(signal.quantity)
        raw = csv_bytes([row(warehouse="+")])
        spec = profile()
        spec.stocks[0].symbols = {"+": ["absent", None]}
        self.assertEqual(self.only(self.read(raw, spec)).stock[0].availability.status, "absent")

    def test_fq17_reserved_transit_not_available(self):
        result = self.read(csv_bytes([row(warehouse="0", reserve="7", transit="9")]), profile())
        stocks = self.only(result).stock
        self.assertEqual([s.availability.status for s in stocks], ["absent", "reserved", "transit"])
        self.assertEqual([s.quantity for s in stocks], [D(0), D(7), D(9)])
        self.assertFalse(any(s.can_reserve for s in stocks))

    def test_fq18_duplicate_quarantine(self):
        raw = csv_bytes([ROW, row(name="Another row"), row(sku="00018")])
        result = self.read(raw, profile())
        self.assertEqual(set(result.offers), {"00018"})
        self.assertEqual(set(result.evidence), {"00018"})
        self.assertEqual(set(result.content), {"00018"})
        self.assertEqual(sum(i["reason"] == "duplicate_id" for i in result.issues), 2)
        self.assertFalse(preview_report(result)["can_import"])

    def test_fq19_identifiers_categories_optional_values(self):
        result = self.read(csv_bytes([row(brand="", mpn="", gtin="0001234567890")]), profile())
        offer = self.only(result)
        self.assertIsNone(offer.product.brand)
        self.assertIsNone(offer.product.mpn)
        self.assertEqual(offer.product.gtin, "0001234567890")
        self.assertEqual(result.categories[offer.product.category_external_id].path,
                         ("IT", "Servers", "Rack"))
        self.assertEqual(offer.product.units, "шт")

    def test_fq20_snapshot_completeness_and_file_identity(self):
        raw = csv_bytes([ROW])
        incomplete = profile(snapshot=True, expected_count=2)
        result = self.read(raw, incomplete)
        self.assertTrue(any(i["reason"] == "row_count_mismatch" for i in result.issues))
        self.assertFalse(preview_report(result)["can_import"])
        with TemporaryDirectory() as folder:
            Path(folder, "sample.csv").write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "preview_rejected"):
                MappedPriceAdapter("fixture", incomplete, folder, "Москва").get_categories()
            complete = profile(snapshot=True, expected_count=1)
            first = MappedPriceAdapter("fixture", complete, folder, "Москва")
            second = MappedPriceAdapter("fixture", complete, folder, "Москва")
            evidence = first.source_evidence("00017")
            self.assertEqual(evidence["snapshot_sha256"], sha256(raw).hexdigest())
            self.assertEqual(evidence, second.source_evidence("00017"))
        # Не проверяет DB dedupe, продление TTL или фактический import.
