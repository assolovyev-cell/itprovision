from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adapters.file_price import FilePriceAdapter
from matching import evaluate_candidate
from normalizer import parse_decimal, parse_int, parse_money
from ocs_adapter import OcsAdapter
from ocs_client import OcsError
from tests.test_adapter import BrokenClient, FakeOcsClient
from tests.test_price_sources import _write_xlsx


class SupplierMvpTests(unittest.TestCase):
    def test_numeric_fields_do_not_turn_text_and_fractional_stock_into_numbers(self):
        for value in ("запрос 100", "1-2", "1E3", "12 34", "5,000,2", "1..50"):
            with self.subTest(value=value):
                self.assertIsNone(parse_decimal(value))
        self.assertIsNone(parse_int("1,5"))
        self.assertEqual(parse_decimal("1,234,567"), Decimal("1234567"))
        self.assertEqual(parse_money("1 234,56 руб."), (Decimal("1234.56"), "RUB"))

    def test_ocs_preserves_vat_as_source_data_and_validates_stock_identity(self):
        row = FakeOcsClient().products_by_categories(["LAP"], "Москва")[0]
        row["product"]["partNumber"] = " ​MPN-001 "
        row["price"]["order"]["currency"] = "rur"
        adapter = OcsAdapter(BrokenClient([row]))
        offer, = adapter.get_offers(["LAP"], "Москва")
        self.assertEqual(offer.prices[0].currency, "RUB")
        self.assertEqual(offer.product.mpn, "MPN-001")
        self.assertEqual(offer.product.vat_percent, Decimal("20"))
        row["locations"].append(row["locations"][0])
        with self.assertRaises(OcsError):
            adapter.get_offers(["LAP"], "Москва")

    def test_softtroni_uses_free_stock_and_marks_transit_and_reserve_nonreservable(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "Stock_test.xlsx"
            _write_xlsx(path, "Stocks", [[], [], [],
                ["Вендор", "Артикул", "Описание", "РРЦ", "Цена", "Распродажа"],
                ["Brand", "001", "Item", "", "1000 RUB", "", 4, 4, "", 8]])
            adapter = FilePriceAdapter(profile="softtroni", config={"price_dir": root, "allow_network": False})
            offer, = adapter.get_offers([], "Москва")
            self.assertEqual(offer.external_product_id, "001")
            self.assertEqual(offer.prices[0].amount, Decimal("1000"))
            self.assertIsNone(offer.available_for_order)
            self.assertEqual({s.location_id: (s.quantity, s.can_reserve) for s in offer.stock},
                             {"msk": (0, False), "msk-transit": (8, False), "msk-reserve": (4, False)})
            self.assertEqual(adapter.observed_at, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))
            digest = adapter.file_digest()
            _write_xlsx(Path(root) / "Stock_other.xlsx", "Stocks", [["new file"]])
            self.assertEqual(adapter.file_digest(), digest)

    def test_3logic_parent_category_row_and_unknown_price_are_retained(self):
        with TemporaryDirectory() as root:
            _write_xlsx(Path(root) / "3Logic_test.xlsx", "Sheet", [[], [], [], [],
                ["Раздел", "Подраздел 1", "Артикул", "Руб.", "Наличие"],
                ["A", "", "001", "по запросу 100", "есть"],
                ["A", "B", "002", "200", "нет"]])
            adapter = FilePriceAdapter(profile="3logic", config={"price_dir": root})
            leaf, = [c.external_id for c in adapter.get_categories() if c.path == ("A", "B")]
            parent, child = adapter.get_offers([leaf], "Москва")
            self.assertEqual(parent.external_product_id, "001")
            self.assertEqual(parent.prices, ())
            self.assertEqual(child.prices[0].price_type, "end_user_web")

    def test_h3c_unknown_and_zero_stock_are_distinct(self):
        with TemporaryDirectory() as root:
            _write_xlsx(Path(root) / "H3C_test.xlsx", "Лист1", [
                ["Product Code", "Product Name", "Qty"], ["0001", "Unknown", "по запросу"],
                ["0002", "Zero", 0]])
            adapter = FilePriceAdapter(profile="h3c", config={"price_dir": root})
            unknown, zero = adapter.get_offers([], "Москва")
            self.assertIsNone(unknown.stock[0].quantity)
            self.assertEqual(unknown.stock[0].availability.status, "unknown")
            self.assertIsNone(unknown.available_for_order)
            self.assertEqual(zero.stock[0].quantity, 0)
            self.assertFalse(zero.available_for_order)

    def test_server_stock_negative_marker_does_not_make_an_offer_available(self):
        with TemporaryDirectory() as root:
            _write_xlsx(Path(root) / "СКЛАД_ТРАНЗИТ.xlsx", "Склад + Транзит", [
                ["Вендор", "Модель", "Склад", "Транзит"], ["Brand", "001", "нет", "***"]])
            adapter = FilePriceAdapter(profile="servers_stock", config={"price_dir": root})
            offer, = adapter.get_offers([], "Москва")
            self.assertFalse(offer.available_for_order)
            self.assertEqual([s.availability.status for s in offer.stock], ["absent", "transit"])
            self.assertFalse(offer.stock[0].can_reserve)
            self.assertEqual(offer.prices, ())

    def test_matching_cleans_invisible_mpn_without_relaxing_brand_conflicts(self):
        source = {"mpn": "X​-1", "brand": "A"}
        self.assertEqual(evaluate_candidate(source, {"mpn": "X-1", "brand": "A"})[2], "mpn_brand_exact")
        self.assertEqual(evaluate_candidate(source, {"mpn": "X-1", "brand": "B"})[2],
                         "mpn_exact_brand_conflict_review")

    def test_file_modified_during_read_is_rejected(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "H3C_test.xlsx"
            _write_xlsx(path, "Лист1", [["Product Code", "Product Name", "Qty"], ["01", "X", 1]])
            adapter = FilePriceAdapter(profile="h3c", config={"price_dir": root})
            read = adapter.source.records

            def mutate(report, *, path):
                records = read(report, path=path)
                with path.open("ab") as file:
                    file.write(b"changed")
                return records

            with patch.object(adapter.source, "records", side_effect=mutate):
                with self.assertRaisesRegex(ValueError, "изменился"):
                    adapter.get_categories()
