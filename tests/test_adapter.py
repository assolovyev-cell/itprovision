"""Модульные тесты преобразования OCS payload -> контракт ITProvision."""
import unittest
from decimal import Decimal

from ocs_adapter import OcsAdapter
from ocs_client import OcsError
from supplier_contract import SupplierAdapter, CONTRACT_VERSION


class FakeOcsClient:
    def categories(self):
        return [{"category": "ROOT", "name": "Каталог", "children": [
            {"category": "LAP", "name": "Ноутбуки", "children": []}]}]

    def products_by_categories(self, categories, city, **options):
        return [{
            "product": {"itemId": "SKU-1", "partNumber": "MPN-001", "producer": "Brand X",
                        "category": "LAP", "itemName": "Laptop", "itemNameRus": "Ноутбук",
                        "productName": "Brand X Laptop", "condition": "Regular", "warranty": 24,
                        "vatPercent": 20, "originalCountryISOCode": "CN",
                        "catalogPath": [{"category": "ROOT", "name": "Каталог"}]},
            "packageInformation": {"weight": 1.5, "width": 0.3, "height": 0.02, "depth": 0.2,
                                   "volume": 0.0012, "minOrderQuantity": 1, "multiplicity": 1, "units": "шт"},
            "price": {"order": {"value": 100, "currency": "RUB"},
                      "priceList": {"value": 110, "currency": "RUB"},
                      "endUser": {"value": 130, "currency": "RUB"},
                      "endUserWeb": {"value": 125, "currency": "RUB"},
                      "mustKeepEndUserPrice": True, "discountB2B": 5},
            "isAvailableForOrder": True,
            "locations": [{"location": "MSK", "type": "ShipmentCity", "description": "Москва",
                           "quantity": {"value": 7, "isGreatThan": True}, "canReserve": True}]
        }]

    def content(self, ids):
        return [{"itemId": "SKU-1", "properties": [
            {"name": "Диагональ", "type": "Number", "unit": "дюйм", "value": 15.6}]}]


class BrokenClient(FakeOcsClient):
    def __init__(self, rows): self.rows = rows
    def products_by_categories(self, categories, city, **options): return self.rows


class AdapterTests(unittest.TestCase):
    def setUp(self): self.adapter = OcsAdapter(FakeOcsClient())

    def test_contract_and_categories(self):
        self.assertIsInstance(self.adapter, SupplierAdapter)
        self.assertEqual(self.adapter.contract_version, CONTRACT_VERSION)
        cats = self.adapter.get_categories()
        self.assertEqual([x.external_id for x in cats], ["ROOT", "LAP"])
        self.assertEqual(cats[1].parent_external_id, "ROOT")
        self.assertEqual(cats[1].path, ("Каталог", "Ноутбуки"))

    def test_offer_mapping_and_decimal_precision(self):
        offer, = self.adapter.get_offers(["LAP"], "Москва")
        self.assertEqual(offer.supplier_code, "ocs")
        self.assertEqual(offer.product.external_id, "SKU-1")
        self.assertEqual(offer.product.mpn, "MPN-001")
        self.assertEqual(offer.product.brand, "Brand X")
        self.assertEqual(offer.prices[0].amount, Decimal("100"))
        self.assertEqual(offer.prices[3].price_type, "end_user_web")
        self.assertEqual(offer.stock[0].quantity, Decimal("7"))
        self.assertTrue(offer.stock[0].quantity_is_lower_bound)
        self.assertTrue(offer.must_keep_rrc)
        self.assertEqual(offer.min_order_quantity, Decimal("1"))

    def test_unknown_stock_is_not_zero(self):
        client = FakeOcsClient()
        row = client.products_by_categories(["LAP"], "Москва")[0]
        row["locations"] = []
        adapter = OcsAdapter(BrokenClient([row]))
        offer, = adapter.get_offers(["LAP"], "Москва")
        self.assertEqual(offer.stock, ())
        self.assertIsNone(offer.available_for_order) if "isAvailableForOrder" not in row else None

    def test_content_mapping(self):
        content, = self.adapter.get_content(["SKU-1"])
        self.assertEqual(content.external_product_id, "SKU-1")
        self.assertEqual(content.properties[0].name, "Диагональ")
        self.assertEqual(content.properties[0].value, "15.6")

    def test_rejects_unrequested_category(self):
        row = FakeOcsClient().products_by_categories(["LAP"], "Москва")[0]
        with self.assertRaises(OcsError):
            OcsAdapter(BrokenClient([row])).get_offers(["OTHER"], "Москва")

    def test_rejects_duplicate_item_id(self):
        row = FakeOcsClient().products_by_categories(["LAP"], "Москва")[0]
        with self.assertRaises(OcsError):
            OcsAdapter(BrokenClient([row, row])).get_offers(["LAP"], "Москва")

    def test_rejects_price_without_currency(self):
        row = FakeOcsClient().products_by_categories(["LAP"], "Москва")[0]
        row["price"]["order"]["currency"] = None
        with self.assertRaises(OcsError):
            OcsAdapter(BrokenClient([row])).get_offers(["LAP"], "Москва")

    def test_rejects_negative_quantity(self):
        row = FakeOcsClient().products_by_categories(["LAP"], "Москва")[0]
        row["locations"][0]["quantity"]["value"] = -1
        with self.assertRaises(OcsError):
            OcsAdapter(BrokenClient([row])).get_offers(["LAP"], "Москва")

    def test_requires_city_and_categories(self):
        with self.assertRaises(ValueError): self.adapter.get_offers(["LAP"], "")
        with self.assertRaises(ValueError): self.adapter.get_offers([], "Москва")


if __name__ == "__main__": unittest.main(verbosity=2)
