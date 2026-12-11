"""Unit-тесты курсов валют (релиз 0.7.0).

Курс берётся из ручной настройки поставщика, из локального файла или с
доверенного сайта ЦБ РФ. Разбор XML проверяется на сохранённом образце —
сеть в тестах не используется.
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from decimal import Decimal

from currency_rates import RateError, RateProvider, load_json_rates, parse_cbr_rates

CBR_SAMPLE = """<?xml version="1.0" encoding="windows-1251"?>
    <ValCurs Date="20.08.2026" name="Foreign Currency Market">
        <Valute ID="R01235"><NumCode>840</NumCode><CharCode>USD</CharCode>
            <Nominal>1</Nominal><Name>Dollar</Name><Value>85,1293</Value></Valute>
        <Valute ID="R01239"><NumCode>978</NumCode><CharCode>EUR</CharCode>
            <Nominal>1</Nominal><Name>Euro</Name><Value>92,5000</Value></Valute>
        <Valute ID="R01375"><NumCode>156</NumCode><CharCode>CNY</CharCode>
            <Nominal>10</Nominal><Name>Yuan</Name><Value>12,3456</Value></Valute>
    </ValCurs>"""


@patch("currency_rates._today", return_value="2026-08-20")
class ManualRateTests(unittest.TestCase):
    def test_manual_rate_is_used(self, _clock):
        provider = RateProvider(manual={"USD": "85.1293"}, source="manual",
                                 as_of="2026-08-20")
        rate = provider.get("USD")
        self.assertEqual(rate.rate, Decimal("85.1293"))
        self.assertEqual(rate.source, "manual")
        self.assertEqual(rate.as_of, "2026-08-20")

    def test_rub_is_identity(self, _clock):
        provider = RateProvider(source="manual")
        self.assertEqual(provider.get("RUB").rate, Decimal(1))

    def test_missing_manual_rate_raises(self, _clock):
        provider = RateProvider(source="manual")
        with self.assertRaises(RateError):
            provider.get("EUR")

    def test_conversion_to_rub(self, _clock):
        provider = RateProvider(manual={"USD": "85.1293"}, source="manual", as_of="2026-08-20")
        amount, rate = provider.to_rub(Decimal("100"), "USD")
        self.assertEqual(amount, Decimal("8512.93"))
        self.assertEqual(rate.currency, "USD")


class CbrParsingTests(unittest.TestCase):
    def test_xml_is_parsed(self):
        rates = parse_cbr_rates(CBR_SAMPLE.encode("utf-8"))
        self.assertEqual(rates["USD"].rate, Decimal("85.1293"))
        self.assertEqual(rates["EUR"].rate, Decimal("92.5"))
        self.assertEqual(rates["CNY"].rate, Decimal("1.23456"))
        self.assertEqual(rates["USD"].source, "cbr")

    def test_broken_xml_raises(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(b"<broken")


class JsonRateTests(unittest.TestCase):
    def test_json_file_is_read(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                             encoding="utf-8")
        with handle:
            json.dump({"USD": {"rate": 85.1293, "date": "2026-08-20"}}, handle)
        try:
            rates = load_json_rates(handle.name)
            self.assertEqual(rates["USD"].rate, Decimal("85.1293"))
            self.assertEqual(rates["USD"].as_of, "2026-08-20")
        finally:
            os.unlink(handle.name)

    def test_missing_file_raises(self):
        with self.assertRaises(RateError):
            load_json_rates("/nonexistent/rates.json")


@patch("currency_rates._today", return_value="2026-08-20")
class OfflineBehaviourTests(unittest.TestCase):
    def test_no_network_allowed_falls_back_to_manual(self, _clock):
        provider = RateProvider(manual={"USD": "85.1293"}, source="cbr",
                                 allow_network=False, as_of="2026-08-20")
        rate = provider.get("USD")
        self.assertEqual(rate.source, "manual")

    def test_no_network_and_no_manual_raises(self, _clock):
        provider = RateProvider(source="cbr", allow_network=False)
        with self.assertRaises(RateError):
            provider.get("EUR")
