from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adapters.mapped_price import MappedPriceAdapter, preview
from import_profile import ImportProfile


def field(name, *, root=False):
    return {"field": name, "root": root}


def literal(value):
    return {"literal": value}


def csv_profile(**overrides):
    data = {"version": "v1", "file_name": "sample.csv", "format": "csv",
            "fields": {"id": field("sku"), "name": field("title"), "unit": field("uom"),
                       "category": field("category"), "vat_percent": field("vat")},
            "prices": {"order": {"amount": field("buy"), "currency": literal("USD"),
                                  "rate": literal("92.123456"), "vat_included": literal("true")},
                       "end_user": {"amount": field("retail"), "currency": literal("RUB")}},
            "stocks": [{"value": field("qty"), "location": literal("main"), "symbols": {"+": ["available", "minimal"]}}]}
    return ImportProfile.model_validate(data | overrides)


HEADER = "sku;title;uom;category;vat;buy;retail;qty\n"
ROW = 'A;"Тест; строка";м;A/B;20%;10,13;1000;2,5\n'


class ProfileTests(unittest.TestCase):
    def test_cp1251_header_mapping_tax_amount_and_fractional_stock(self):
        profile = csv_profile(encoding="cp1251", header_row=2, data_start=4)
        batch = preview(("notice\n" + HEADER + "skip\n" + ROW).encode("cp1251"), profile, "test", "City")
        self.assertEqual(batch.issues, [])
        offer = batch.offers["A"]
        self.assertEqual(offer.stock[0].quantity, Decimal("2.5"))
        self.assertEqual(offer.product.vat_percent, Decimal("20"))
        self.assertEqual(offer.product.units, "м")
        price, retail = offer.prices
        self.assertEqual((price.amount, price.currency), (Decimal("10.13"), "USD"))
        self.assertEqual(retail.price_type, "end_user")
        self.assertTrue(batch.evidence["A"]["prices"]["order"]["vat_included"])
        self.assertEqual(batch.evidence["A"]["prices"]["order"]["rate"]["value"], "92.123456")
        self.assertEqual(batch.categories[offer.product.category_external_id].path, ("A", "B"))

    def test_explicit_decimal_separator_preserves_three_fractional_digits(self):
        profile = csv_profile(decimal_separator=",")
        profile.prices["order"].rate.literal = "92,123456"
        batch = preview((HEADER + ROW.replace("2,5", "2,555")).encode(), profile, "test", "City")
        self.assertEqual(batch.issues, [])
        self.assertEqual(batch.offers["A"].stock[0].quantity, Decimal("2.555"))

    def test_quarantine_duplicates_wrong_shape_and_negative_values(self):
        text = HEADER + ROW + ROW.replace('10,13', '15')
        text += "B;Wrong;шт;A;20%;-1;100;2\nC;Wrong;шт;A;20%;1;100;-2\nD;Too few\n"
        batch = preview(text.encode(), csv_profile(), "test", "City")
        self.assertEqual(batch.offers, {})
        self.assertEqual({i["row"] for i in batch.issues if i["row"]}, {2, 3, 4, 5, 6})
        self.assertEqual(sum(i["reason"] == "duplicate_id" for i in batch.issues), 2)
        self.assertTrue(any(i["field"] == "stocks.main" and i["raw"] == "-2" for i in batch.issues))
        self.assertTrue(any(i["reason"] == "field_count_mismatch" and "Too few" in i["raw"] for i in batch.issues))

    def test_snapshot_count_and_profile_path_are_fail_closed(self):
        with self.assertRaises(ValueError):
            csv_profile(snapshot=True)
        with self.assertRaises(ValueError):
            csv_profile(file_name="../sample.csv")
        with TemporaryDirectory() as folder:
            Path(folder, "sample.csv").write_text(HEADER + ROW, encoding="utf-8")
            profile = csv_profile(snapshot=True, expected_count=2)
            adapter = MappedPriceAdapter("test", profile, folder, "City")
            with self.assertRaisesRegex(ValueError, "preview_rejected"):
                adapter.get_categories()

    def test_xlsx_and_separate_stock_symbols(self):
        from openpyxl import Workbook
        book = Workbook()
        book.active.append(["sku", "title", "uom", "category", "vat", "buy", "retail", "qty"])
        book.active.append(["X", "Item", "бухта", "C", "", "", 10, "+"])
        raw = BytesIO()
        book.save(raw)
        batch = preview(raw.getvalue(), csv_profile(file_name="sample.xlsx", format="xlsx"), "test", "City")
        self.assertEqual(batch.issues, [])
        offer = batch.offers["X"]
        self.assertEqual([p.price_type for p in offer.prices], ["end_user"])
        self.assertEqual(offer.stock[0].availability.quantity_kind, "qualitative")
        self.assertIsNone(offer.stock[0].quantity)

    def test_xml_and_yml_with_nested_warehouses_and_category_tree(self):
        base = {"version": "v1", "fields": {"id": field("@id"), "name": field("name"), "category": field("category")},
                "categories": {"collection": "categories/c", "id": field("@id"), "parent": field("@parent"),
                               "name": field("#text")},
                "rows": "items/item", "stocks": [{"collection": "warehouses/w",
                    "location": field("@id"), "value": field("@qty")}],
                "properties": {"spec": field("spec")}}
        content = '''<categories><c id="1">Root</c><c id="2" parent="1">Child</c></categories>
            <items><item id="A"><name>Item</name><category>2</category><spec>Spec</spec>
            <warehouses><w id="X" qty="2.25"/><w id="Y" qty="&gt;3"/></warehouses></item></items>'''
        for kind, root in (("xml", "erp"), ("yml", "yml_catalog")):
            with self.subTest(kind=kind):
                profile = ImportProfile.model_validate(base | {"file_name": f"sample.{kind}", "format": kind, "root_tag": root})
                result = preview(f"<{root}>{content}</{root}>".encode(), profile, "test", "City")
                self.assertEqual(result.issues, [])
                self.assertEqual(result.categories["2"].path, ("Root", "Child"))
                self.assertEqual(result.offers["A"].stock[0].quantity, Decimal("2.25"))
                self.assertTrue(result.offers["A"].stock[1].quantity_is_lower_bound)
                self.assertEqual(result.content["A"].properties[0].value, "Spec")
        for raw, reason in ((b'<!DOCTYPE erp><erp/>', "xml_dtd_forbidden"),
                            (b'<erp>' + b'<x>' * 33 + b'</x>' * 33 + b'</erp>', "xml_limit"),
                            (b'<erp><invalid></erp>', "xml_malformed")):
            profile = ImportProfile.model_validate(base | {"file_name": "sample.xml", "format": "xml", "root_tag": "erp"})
            self.assertEqual(preview(raw, profile, "test", "City").issues[0]["reason"], reason)
