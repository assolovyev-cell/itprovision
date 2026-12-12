"""AD01–AD08: общая выборка файловых категорий, синтетика без БД."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adapters.file_categories import selected_file_categories
from adapters.file_price import FilePriceAdapter
from adapters.mapped_price import MappedPriceAdapter
from supplier_contract import SupplierAdapter, SupplierCategory
from tests.test_file_import_extended import csv_bytes, profile, row
from tests.test_price_sources import _write_xlsx


class FileCategoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rows = [row(sku="001", category="A"),
                     row(sku="002", category="A/B"),
                     row(sku="003", category="C/D")]

    def adapter(self, *, snapshot=False, rows=None, expected_count=None):
        data = self.rows if rows is None else rows
        spec = profile(snapshot=snapshot, expected_count=len(data) if expected_count is None else expected_count)
        (self.root / spec.file_name).write_bytes(csv_bytes(data))
        return MappedPriceAdapter("fixture", spec, self.root, "Москва")

    def categories(self, adapter):
        return {category.path: category.external_id for category in adapter.get_categories()}

    def ids(self, adapter, requested):
        return tuple(offer.external_product_id for offer in adapter.get_offers(requested, "Москва"))

    def test_ad01_helper_ancestors(self):
        categories = [SupplierCategory("fixture", "A", "A"),
                      SupplierCategory("fixture", "B", "B", "A"),
                      SupplierCategory("fixture", "C", "C", "B"),
                      SupplierCategory("fixture", "D", "D")]
        self.assertEqual(selected_file_categories(categories, ["C"]), {"A", "B", "C"})
        self.assertIsNone(selected_file_categories(categories, []))
        self.assertEqual(selected_file_categories(categories, ["unknown"]), {"unknown"})

    def test_ad02_independent_mapped_branches(self):
        adapter = self.adapter()
        self.assertIsInstance(adapter, SupplierAdapter)
        cat = self.categories(adapter)
        self.assertEqual(self.ids(adapter, [cat[("A", "B")]]), ("001", "002"))
        self.assertEqual(self.ids(adapter, [cat[("C", "D")]]), ("003",))

    def test_ad03_empty_unknown(self):
        adapter = self.adapter()
        self.assertEqual(self.ids(adapter, []), ("001", "002", "003"))
        self.assertEqual(self.ids(adapter, ["unknown"]), ())
        self.assertFalse(adapter.full_snapshot)

    def test_ad04_parent_and_repeated_ids(self):
        adapter = self.adapter()
        cat = self.categories(adapter)
        self.assertEqual(self.ids(adapter, [cat[("A",)]]), ("001",))
        self.assertEqual(self.ids(adapter, [cat[("A", "B")]] * 2), ("001", "002"))

    def test_ad05_full_snapshot_all_leaves(self):
        adapter = self.adapter(snapshot=True)
        cat = self.categories(adapter)
        all_offers = adapter.get_offers([], "Москва")
        chosen = adapter.get_offers([cat[("A", "B")], cat[("C", "D")]], "Москва")
        self.assertEqual(chosen, all_offers)
        self.assertEqual(tuple(o.external_product_id for o in chosen), ("001", "002", "003"))
        self.assertTrue(adapter.full_snapshot)
        self.assertEqual(tuple(c.external_product_id for c in adapter.get_content(["001", "002", "003"])),
                         ("001", "002", "003"))
        self.assertEqual(adapter.source_evidence("001")["snapshot_sha256"], adapter.source_sha256)

    def test_ad06_incomplete_category_selection_rejected(self):
        adapter = self.adapter(snapshot=True)
        cat = self.categories(adapter)
        for requested in ([cat[("A", "B")]], ["unknown"]):
            with self.subTest(requested=requested):
                with self.assertRaisesRegex(ValueError, "partial_category_selection_for_snapshot"):
                    self.ids(adapter, requested)
        self.assertTrue(adapter.full_snapshot)
        self.assertEqual(self.ids(adapter, []), ("001", "002", "003"))

    def test_ad07_validation_before_selection(self):
        invalid = self.adapter(rows=[self.rows[0], row(sku="003", category="C/D", buy="-1")])
        with self.assertRaisesRegex(ValueError, "preview_rejected"):
            self.ids(invalid, ["unknown"])
        incomplete = self.adapter(snapshot=True, expected_count=4)
        with self.assertRaisesRegex(ValueError, "preview_rejected"):
            self.ids(incomplete, [])
        valid = self.adapter()
        with self.assertRaisesRegex(ValueError, "shipment_city mismatch"):
            valid.get_offers([], "Другой город")

    def test_ad08_legacy_mapped_category_parity(self):
        _write_xlsx(self.root / "3Logic_test.xlsx", "Sheet", [[], [], [], [],
            ["Раздел", "Подраздел 1", "Артикул", "Руб.", "Наличие"],
            ["A", "", "001", "100", "есть"],
            ["A", "B", "002", "200", "нет"],
            ["C", "D", "003", "300", "есть"]])
        legacy = FilePriceAdapter(profile="3logic", config={"price_dir": str(self.root),
                                                           "allow_network": False})
        mapped = self.adapter()
        for path in (("A",), ("A", "B"), ("C", "D")):
            with self.subTest(path=path):
                self.assertEqual(self.ids(legacy, [self.categories(legacy)[path]]),
                                 self.ids(mapped, [self.categories(mapped)[path]]))
        self.assertEqual(self.ids(legacy, []), self.ids(mapped, []))
        self.assertEqual(self.ids(legacy, ["unknown"]), self.ids(mapped, ["unknown"]))
