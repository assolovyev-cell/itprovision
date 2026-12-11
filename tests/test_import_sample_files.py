"""Private sample acceptance. The source files are supplied outside the repository."""
import os
from pathlib import Path
import unittest
from xml.sax.saxutils import escape

from adapters.mapped_price import preview
from import_profile import ImportProfile
from tests.test_import_profiles import field, literal


def build_profile(path, fields, **settings):
    return ImportProfile.model_validate(dict(version="samples-1", file_name=path.name,
        format=path.suffix.lstrip("."), fields={key: field(value) for key, value in fields.items()}) | settings)


def price(name, currency):
    return {"amount": field(name), "currency": literal(currency)}


def stock(name, warehouse, kind="warehouse"):
    return {"value": field(name), "location": literal(warehouse), "kind": kind}


@unittest.skipUnless(os.getenv("ITPROVISION_IMPORT_SAMPLE_DIR"), "private sample files not configured")
class NewImportSamples(unittest.TestCase):
    def sample(self, prefix):
        root = Path(os.environ["ITPROVISION_IMPORT_SAMPLE_DIR"])
        path, = list(root.glob(prefix + "_*"))
        return path

    def test_servers_xlsx(self):
        path = self.sample("01")
        profile = build_profile(path, {"id": "SKU", "name": "ProductName", "brand": "Brand",
                                       "category": "Category"},
            prices={"order": price("PriceUSD", "USD")},
            stocks=[stock("StockMoscow", "MSK"), stock("TransitQty", "TRANSIT", "transit")],
            properties={"Specs": field("Specs")})
        batch = preview(path.read_bytes(), profile, "sample", "City")
        self.assertEqual(batch.rows, 100)
        self.assertTrue(any(i["reason"] == "duplicate_id" for i in batch.issues))
        self.assertTrue(any(i["reason"] == "invalid_id" for i in batch.issues))
        self.assertTrue(any(i["field"] == "prices.order.amount" for i in batch.issues))
        self.assertTrue(any(i["field"] == "stocks.MSK" for i in batch.issues))
        self.assertTrue(any(str(p.amount) == "4120.50" for o in batch.offers.values() for p in o.prices))

    def test_network_csv(self):
        path = self.sample("02")
        profile = build_profile(path, {"id": "VendorCode", "name": "ModelName", "brand": "Manufacturer",
                                       "category": "Group", "vat_percent": "VAT"},
            prices={"order": price("PriceRUB", "RUB")}, stocks=[stock("StockQty", "MSK")])
        batch = preview(path.read_bytes(), profile, "sample", "City")
        self.assertEqual(batch.rows, 100)
        self.assertTrue(any(i["row"] == 47 and i["reason"] == "field_count_mismatch" for i in batch.issues))
        self.assertTrue(any(i["reason"] == "duplicate_id" for i in batch.issues))
        self.assertTrue(any(i["field"] == "vat_percent" for i in batch.issues))

    def test_passive_csv(self):
        path = self.sample("03")
        profile = build_profile(path, {"id": "Article", "name": "Title", "brand": "Brand",
                                       "category": "Category", "unit": "Unit"}, delimiter=",",
            prices={"order": price("WholesaleRUB", "RUB"), "end_user": price("RetailRUB", "RUB")},
            stocks=[stock("Stock", "MSK")])
        batch = preview(path.read_bytes(), profile, "sample", "City")
        self.assertEqual(batch.rows, 100)
        self.assertEqual(sum(i["reason"] == "duplicate_id" for i in batch.issues), 2)
        self.assertTrue(any([p.price_type for p in o.prices] == ["end_user"] for o in batch.offers.values()))

    def test_yml_original_and_diagnostic_copy(self):
        path = self.sample("04")
        profile = build_profile(path, {"id": "@id", "name": "name", "brand": "vendor",
                                       "mpn": "vendorCode", "category": "categoryId", "orderable": "@available"},
            format="yml", root_tag="yml_catalog", rows="shop/offers/offer",
            categories={"collection": "shop/categories/category", "id": field("@id"),
                        "name": field("#text"), "parent": field("@parentId")},
            rates={"collection": "shop/currencies/currency", "currency": field("@id"), "rate": field("@rate")},
            prices={"end_user_web": {"amount": field("price"), "currency": field("currencyId")}},
            stocks=[stock("stock", "MAIN")])
        batch = self.verify_xml(path, profile, 65, "name")
        self.assertEqual(batch.rows, 100)
        self.assertTrue(batch.offers)
        self.assertTrue(all(p.price_type == "end_user_web" for o in batch.offers.values() for p in o.prices))

    def test_erp_xml_original_and_diagnostic_copy(self):
        path = self.sample("05")
        profile = build_profile(path, {"id": "SKU", "name": "Title", "brand": "Manufacturer",
                                       "category": "Category"}, root_tag="PriceListExport", rows="Item",
            prices={"order": {"amount": field("Prices/Partner"), "currency": field("@Currency", root=True),
                              "vat_included": field("@VatIncluded", root=True)},
                    "end_user": {"amount": field("Prices/Retail"), "currency": field("@Currency", root=True)}},
            properties={"WeightKg": field("WeightKg")},
            stocks=[{"collection": "Warehouses/Warehouse", "value": field("@qty"), "location": field("@name")}])
        batch = self.verify_xml(path, profile, 1063, "Title")
        self.assertEqual(batch.rows, 100)
        self.assertTrue(any(len(o.stock) == 2 for o in batch.offers.values()))

    def verify_xml(self, path, profile, line, element):
        original = path.read_bytes()
        batch = preview(original, profile, "sample", "City")
        self.assertEqual((batch.issues[0]["reason"], batch.issues[0]["row"]), ("xml_malformed", line))
        self.assertFalse(batch.offers)
        lines = original.decode().splitlines(keepends=True)
        opening, closing = f"<{element}>", f"</{element}>"
        start, end = lines[line-1].index(opening) + len(opening), lines[line-1].rindex(closing)
        value = lines[line-1][start:end]
        lines[line-1] = lines[line-1][:start] + escape(value) + lines[line-1][end:]
        return preview("".join(lines).encode(), profile, "sample", "City")


@unittest.skipUnless(os.getenv("ITPROVISION_PRICE_DIR"), "private XLS sample not configured")
class LegacyXlsMappedSample(unittest.TestCase):
    def test_xls_position_mapping_accepts_repeated_headers(self):
        path, = list(Path(os.environ["ITPROVISION_PRICE_DIR"]).glob("Stock*.xls"))
        profile = ImportProfile.model_validate({
            "version": "xls-sample-1", "file_name": path.name, "format": "xls", "sheet": "Stocks", "header_row": 4,
            "fields": {"id": {"column": 2}, "name": {"column": 3}, "brand": {"column": 1}},
            "prices": {"order": {"amount": {"column": 5}}},
            "stocks": [{"location": literal("MSK"), "value": {"column": 9}}]})
        batch = preview(path.read_bytes(), profile, "sample", "City")
        self.assertGreater(len(batch.offers), 2000)
        self.assertTrue(any(offer.prices for offer in batch.offers.values()))
