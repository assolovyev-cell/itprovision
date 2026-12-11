"""Unit-тесты разбора прайс-файлов (релиз 0.7.0).

Фикстуры строятся в памяти тем же форматом, что и реальные прайсы:
многоуровневая шапка SoftTroni, разделы 3Logic, блоки H3C, матрица серверов.
Тесты не требуют PostgreSQL и не требуют наличия прайсов на диске.
"""
import os
import shutil
import tempfile
import unittest
from decimal import Decimal

from normalizer import NormalizationReport
from price_sources import get_source


def _write_xlsx(path, sheet, rows):
    from openpyxl import Workbook

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = sheet
    for row in rows:
        worksheet.append(row)
    workbook.save(path)
    return path


class PriceSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="itprovision-prices-")

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _three_logic(self):
        rows = [["", "", "3Logic Group — прайс"]]
        rows.append(["20.08.2026", "05:14:01"])
        rows.append([])
        rows.append([])
        rows.append(["Раздел", "Подраздел 1", "Подраздел 2", "Бренд", "Артикул",
                     "Partnumber", "Наименование", "Цена $", "Дата курса", "Курс",
                     "Руб.", "Наличие", "В упаковке", "Объем за шт.", "Брутто",
                     "Гарантия, мес", "Ссылка", "Категория", "Модель ТМЦ"])
        rows.append(["Комплектующие для серверов", "FC HBA адаптеры", "HBA-адаптеры",
                     "Lenovo", "213253", "01CV760", "QLogic 16Gb", "948.41",
                     "2026-08-20 00:00:00", "85.1293", "80737.48", "есть", "1",
                     "0.00409", "0.434", "36", "Ссылка", "HBA-адаптер", "01CV760"])
        rows.append(["Комплектующие для серверов", "FC HBA адаптеры", "HBA-адаптеры",
                     "HPE", "130912", "R2E09A", "SN1610Q", "950.45",
                     "2026-08-20 00:00:00", "85.1293", "80911.14", "Резерв", "10",
                     "0.00485", "0.47", "36", "Ссылка", "HBA-адаптер", "R2E09A"])
        return _write_xlsx(os.path.join(self.directory, "3Logic_test.xlsx"), "Sheet", rows)

    def _softtroni(self):
        rows = [["https://t.me/SoftTroni"] + [""] * 33]
        rows.append([""] * 34)
        rows.append(["23.11.2026 5:29:09", "", "", "Прейскуранты"] + [""] * 30)
        rows.append(["Вендор", "Артикул", "Описание", "РРЦ", "Цена", "Распродажа",
                     "На складе", "Резерв", "Свободно", "Количество", "Ожид. дата",
                     "", "На складе", "Резерв", "Свободно", "", "На складе", "Резерв",
                     "Свободно", "На складе", "Резерв", "Свободно", "На складе",
                     "Резерв", "Свободно", "На складе", "Резерв", "Свободно",
                     "На складе", "Резерв", "Свободно"] + ["", "", ""])
        rows.append(["2N", "0", "", "", "", "", "", "", "", "", "", "", "", "", "",
                     "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "",
                     "", "", "", "", "", ""])
        rows.append(["2N", "2N1120102", "Телефон 2N", "1000,00 EUR", "75888,87 RUB", "",
                     "1", "", "1", "", "", "", "", "", "", "", "", "", "", "", "", "",
                     "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", ""])
        return _write_xlsx(os.path.join(self.directory, "Stock_test.xlsx"), "Stocks", rows)

    def _h3c(self):
        rows = [["Product Code", "Product Name", "Description", "Qty",
                 "Аналог от Cisco", "Аналог от Huawei"]]
        rows.append(["Коммутаторы ядра/Spine", "", "", "", "", ""])
        rows.append(["0235A3K5", "LS-9850-32H-A", "H3C S9850-32H", "30",
                     "Cisco Nexus 9332C", "CloudEngine 8850-32CQ-EI"])
        rows.append(["0231A0QM", "LSVM1AC650", "650W AC Power Supply Module", "60", "", ""])
        rows.append(["0231A0QM", "LSVM1AC650", "650W AC Power Supply Module", "15", "", ""])
        return _write_xlsx(os.path.join(self.directory, "H3C_test.xlsx"), "Лист1", rows)

    def _servers(self):
        rows = [["Unnamed: 0", "Вендор", "Модель", "Форм-фактор", "Процессор", "Память",
                 "Диски", "PCIe", "PSU", "Склад", "Транзит"]]
        rows.append(["1.0", "MSI", "CG290-S3063", "2U", "1x Xeon 6500/6700", "16xDDR5",
                     "4xU.2", "4x PCIe 5.0 x16", "4x 2400W", "**", ""])
        rows.append(["2.0", "Dell", "R760", "2U", "2x Xeon", "32xDDR5", "16x SFF",
                     "2x PCIe 5.0 x16", "2x 2400W", "**", "***"])
        return _write_xlsx(os.path.join(self.directory, "Серверы СКЛАД_ТРАНЗИТ.xlsx"),
                           "Склад + Транзит", rows)

    # --- 3Logic ---
    def test_three_logic_reads_rows_and_prices(self):
        self._three_logic()
        report = NormalizationReport(source="3logic")
        records = get_source("3logic", price_dir=self.directory).records(report)
        self.assertEqual(len(records), 2)
        first = records[0]
        self.assertEqual(first.external_id, "213253")
        self.assertEqual(first.mpn, "01CV760")
        self.assertEqual(first.brand, "Lenovo")
        self.assertEqual(first.category_path, ("Комплектующие для серверов",
                                              "FC HBA адаптеры", "HBA-адаптеры"))
        self.assertEqual(first.prices, (("end_user_web", Decimal("80737.48"), "RUB"),))
        self.assertEqual(first.availability, "in_stock")
        self.assertEqual(records[1].availability, "reserved")

    # --- SoftTroni ---
    def test_softtroni_skips_group_headers_and_keeps_currencies(self):
        self._softtroni()
        report = NormalizationReport(source="softtroni")
        records = get_source("softtroni", price_dir=self.directory).records(report)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.external_id, "2N1120102")
        self.assertEqual(record.brand, "2N")
        prices = dict((price_type, (amount, currency))
                      for price_type, amount, currency in record.prices)
        self.assertEqual(prices["end_user_web"], (Decimal("1000.00"), "EUR"))
        self.assertEqual(prices["order"], (Decimal("75888.87"), "RUB"))
        self.assertTrue(record.must_keep_rrc)
        self.assertEqual([stock[0] for stock in record.stocks], ["msk"])
        self.assertEqual(report.summary()["skipped_count"], 1)

    # --- H3C ---
    def test_h3c_merges_repeated_codes(self):
        self._h3c()
        report = NormalizationReport(source="h3c")
        records = get_source("h3c", price_dir=self.directory).records(report)
        self.assertEqual(len(records), 2)
        by_code = dict((record.external_id, record) for record in records)
        self.assertEqual(by_code["0235A3K5"].stocks[0][1], Decimal("30"))
        self.assertEqual(by_code["0231A0QM"].stocks[0][1], Decimal("75"))
        self.assertEqual(by_code["0235A3K5"].category_path, ("Коммутаторы ядра/Spine",))
        self.assertEqual(by_code["0235A3K5"].prices, ())

    # --- серверы ---
    def test_servers_stock_keeps_specifications(self):
        self._servers()
        report = NormalizationReport(source="servers_stock")
        records = get_source("servers_stock", price_dir=self.directory).records(report)
        self.assertEqual(len(records), 2)
        record = records[0]
        self.assertEqual(record.external_id, "CG290-S3063")
        self.assertEqual(record.brand, "MSI")
        self.assertEqual(record.category_path, ("Серверы",))
        self.assertIn(("Форм-фактор", "2U"), record.properties)
        self.assertEqual(record.availability, "in_stock")

    # --- общие правила ---
    def test_missing_file_is_reported(self):
        with self.assertRaises(FileNotFoundError):
            get_source("3logic", price_dir=self.directory).records(NormalizationReport())

    def test_unknown_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            get_source("nonexistent", price_dir=self.directory)


class RealPriceFilesTests(unittest.TestCase):
    """Разбор настоящих прайсов, если они положены в каталог прайсов."""

    def test_real_files_are_parsed(self):
        directory = os.getenv("ITPROVISION_PRICE_DIR", "")
        if not directory or not os.path.isdir(directory):
            self.skipTest("каталог прайсов не задан")
        expectations = {"3logic": 1000, "softtroni": 500, "h3c": 50, "servers_stock": 10}
        for code, minimum in expectations.items():
            with self.subTest(profile=code):
                try:
                    records = get_source(code, price_dir=directory).records(NormalizationReport())
                except FileNotFoundError:
                    self.skipTest(f"файла профиля {code} нет в каталоге")
                self.assertGreaterEqual(len(records), minimum)
