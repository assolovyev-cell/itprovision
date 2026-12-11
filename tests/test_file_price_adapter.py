"""Unit-тесты адаптера «прайс-файл» (релиз 0.7.0).

Адаптер должен отдавать предложения по контракту `SupplierAdapter`: категории,
товары, цены в рублях и остатки по складам. Курсы: ручные значения поставщика;
цена без курса пропускается, а не заменяется нулём.
"""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch
from decimal import Decimal

from adapters.file_price import FilePriceAdapter


class FilePriceAdapterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="itprovision-adapter-")
        self._write_three_logic()
        self._write_softtroni()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _write_three_logic(self):
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Sheet"
        for _ in range(4):
            sheet.append([])
        sheet.append(["Раздел", "Подраздел 1", "Подраздел 2", "Бренд", "Артикул",
                      "Partnumber", "Наименование", "Цена $", "Дата курса", "Курс",
                      "Руб.", "Наличие", "В упаковке", "Объем за шт.", "Брутто",
                      "Гарантия, мес", "Ссылка", "Категория", "Модель ТМЦ"])
        sheet.append(["Комплектующие для серверов", "FC HBA адаптеры", "HBA-адаптеры",
                      "Lenovo", "213253", "01CV760", "QLogic 16Gb", "948.41",
                      "2026-08-20 00:00:00", "85.1293", "80737.48", "есть", "1",
                      "0.00409", "0.434", "36", "Ссылка", "HBA-адаптер", "01CV760"])
        workbook.save(os.path.join(self.directory, "3Logic_test.xlsx"))

    def _write_softtroni(self):
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Stocks"
        for _ in range(3):
            sheet.append([])
        sheet.append(["Вендор", "Артикул", "Описание", "РРЦ", "Цена", "Распродажа",
                      "На складе", "Резерв", "Свободно", "Количество", "Ожид. дата"] +
                     [""] * 23)
        sheet.append(["2N", "2N1120102", "Телефон 2N", "1000,00 EUR", "75888,87 RUB", "",
                      "1", "", "1", "", ""] + [""] * 23)
        workbook.save(os.path.join(self.directory, "Stock_test.xlsx"))

    # --- 3Logic ---
    def test_categories_are_built_from_path(self):
        adapter = FilePriceAdapter(profile="3logic", config={"price_dir": self.directory})
        categories = adapter.get_categories()
        self.assertEqual(len(categories), 3)
        self.assertEqual([category.name for category in categories],
                         ["Комплектующие для серверов", "FC HBA адаптеры", "HBA-адаптеры"])
        self.assertEqual(categories[-1].parent_external_id, categories[-2].external_id)

    def test_offer_follows_contract(self):
        adapter = FilePriceAdapter(profile="3logic", config={"price_dir": self.directory})
        categories = adapter.get_categories()
        leaves = [category.external_id for category in categories
                  if not any(other.parent_external_id == category.external_id
                             for other in categories)]
        offers = adapter.get_offers(leaves, "Москва")
        self.assertEqual(len(offers), 1)
        offer = offers[0]
        self.assertEqual(offer.supplier_code, "three_logic")
        self.assertEqual(offer.external_product_id, "213253")
        self.assertEqual(offer.product.mpn, "01CV760")
        self.assertEqual(offer.shipment_city, "Москва")
        self.assertEqual(len(offer.prices), 1)
        self.assertEqual(offer.prices[0].price_type, "end_user_web")
        self.assertEqual(offer.prices[0].amount, Decimal("80737.48"))
        self.assertEqual(offer.prices[0].currency, "RUB")
        self.assertTrue(offer.available_for_order)
        self.assertEqual(offer.product.warranty, "36")
        self.assertEqual(offer.product.volume_m3, Decimal("0.00409"))

    def test_content_carries_properties(self):
        adapter = FilePriceAdapter(profile="3logic", config={"price_dir": self.directory})
        contents = adapter.get_content(["213253"])
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0].supplier_code, "three_logic")

    # --- SoftTroni: валюты и курсы ---
    @patch("currency_rates._today", return_value="2026-08-20")
    def test_foreign_currency_is_converted_with_manual_rate(self, _clock):
        adapter = FilePriceAdapter(profile="softtroni",
                                   config={"price_dir": self.directory,
                                            "rates": {"EUR": "92.5"},
                                            "rate_as_of": "2026-08-20",
                                            "rate_source": "manual"})
        categories = adapter.get_categories()
        offers = adapter.get_offers([category.external_id for category in categories], "Москва")
        self.assertEqual(len(offers), 1)
        prices = dict((price.price_type, price) for price in offers[0].prices)
        self.assertEqual(prices["end_user_web"].amount, Decimal("92500.00"))
        self.assertEqual(prices["end_user_web"].currency, "RUB")
        self.assertEqual(prices["order"].amount, Decimal("75888.87"))
        self.assertTrue(offers[0].must_keep_rrc)
        self.assertEqual(offers[0].stock[0].location_id, "msk")

    def test_price_without_rate_is_skipped_not_zeroed(self):
        adapter = FilePriceAdapter(profile="softtroni",
                                   config={"price_dir": self.directory,
                                            "rate_source": "manual"})
        categories = adapter.get_categories()
        offers = adapter.get_offers([category.external_id for category in categories], "Москва")
        prices = dict((price.price_type, price) for price in offers[0].prices)
        self.assertNotIn("end_user_web", prices)
        self.assertEqual(prices["order"].amount, Decimal("75888.87"))
        reasons = [item["reason"] for item in adapter.report.skipped]
        self.assertIn("rate_unavailable", reasons)

    def test_missing_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            FilePriceAdapter(profile="nonexistent", config={"price_dir": self.directory})
