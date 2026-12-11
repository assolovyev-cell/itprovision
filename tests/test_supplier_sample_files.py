"""Offline acceptance for the four supplied sample prices (files stay outside Git)."""
from collections import Counter
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from adapters.file_price import FilePriceAdapter


@unittest.skipUnless(os.getenv("ITPROVISION_SUPPLIER_SAMPLE_DIR"), "sample price directory not configured")
class SupplierSampleFiles(unittest.TestCase):
    def load_offers(self, profile, **settings):
        root = Path(os.environ["ITPROVISION_SUPPLIER_SAMPLE_DIR"])
        self.assertTrue(root.is_dir())
        adapter = FilePriceAdapter(profile=profile, config={
            "price_dir": str(root), "allow_network": False, **settings,
        })
        categories = adapter.get_categories()
        self.assertTrue(categories)
        leaves = {c.external_id for c in categories} - {c.parent_external_id for c in categories}
        offers = adapter.get_offers(leaves, "Москва")
        self.assertEqual(len(offers), len(adapter.records()))
        self.assertEqual(len(offers), len({offer.external_product_id for offer in offers}))
        for offer in offers:
            self.assertTrue(offer.external_product_id)
            self.assertEqual(offer.product.external_id, offer.external_product_id)
            self.assertIsNone(offer.product.vat_percent)
            self.assertTrue(all(p.amount.is_finite() and p.amount >= 0 and p.currency == "RUB"
                                for p in offer.prices))
            self.assertTrue(all(s.quantity is None or s.quantity >= 0 for s in offer.stock))
            self.assertTrue(all(s.can_reserve is False for s in offer.stock if
                                s.location_id == "transit" or s.location_id.endswith(("-reserve", "-transit"))))
        return adapter, offers

    def test_three_logic_keeps_all_items_and_source_rrp(self):
        _, offers = self.load_offers("3logic")
        self.assertEqual(len(offers), 8224)
        self.assertEqual(Counter(p.price_type for o in offers for p in o.prices), {"end_user_web": 8224})
        self.assertTrue(any(o.available_for_order is False for o in offers))

    def test_softtroni_preserves_procurement_and_handles_foreign_prices(self):
        adapter, offers = self.load_offers("softtroni")
        self.assertEqual(len(offers), 2216)
        self.assertEqual(sum(p.price_type == "order" for o in offers for p in o.prices), 2213)
        self.assertEqual(Counter(row["reason"] for row in adapter.report.skipped)["rate_unavailable"], 962)
        with patch("currency_rates._today", return_value="2026-01-15"):
            converted, converted_offers = self.load_offers(
                "softtroni", rates={"USD": "91.25", "EUR": "100.50"}, rate_as_of="2026-01-15")
        self.assertEqual(converted.report.counters["price_converted"], 962)
        self.assertEqual(sum(p.price_type == "order" for o in converted_offers for p in o.prices), 2216)

    def test_h3c_imports_aggregated_stock_without_procurement_price(self):
        _, offers = self.load_offers("h3c")
        self.assertEqual(len(offers), 109)
        self.assertTrue(all(o.stock and not o.prices for o in offers))

    def test_servers_imports_stock_and_non_reservable_transit_without_prices(self):
        _, offers = self.load_offers("servers_stock")
        self.assertEqual(len(offers), 18)
        self.assertEqual(sum(o.available_for_order is True for o in offers), 10)
        self.assertTrue(any(s.location_id == "transit" for o in offers for s in o.stock))
        self.assertTrue(all(not o.prices for o in offers))
