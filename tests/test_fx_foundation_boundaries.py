"""Offline boundary coverage; never contacts any external data provider."""
import json
import tempfile
import sys
from types import SimpleNamespace
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from currency_rates import (
    CBR_CACHE_SOURCE, CBR_URL, Rate, RateError, RateProvider,
    cached_rate, fetch_cbr_rates, load_json_rates, parse_cbr_rates, store_rates,
)

DAY = "2026-12-08"
# Values verified against https://www.cbr.ru/key-indicators/ for 08.12.2026.
# XML reconstructed for tests; not an original downloaded CBR response.
CBR_FIXTURE = b'''<ValCurs Date="08.12.2026">
  <Valute><CharCode>USD</CharCode><Nominal>1</Nominal><Value>83,2502</Value></Valute>
  <Valute><CharCode>EUR</CharCode><Nominal>1</Nominal><Value>89,9185</Value></Valute>
  <Valute><CharCode>CNY</CharCode><Nominal>1</Nominal><Value>12,4330</Value></Valute>
</ValCurs>'''


def usd(day=DAY, source="cbr", rate="83.2502"):
    return Rate("USD", Decimal(rate), source, day)


class FXFoundationBoundaries(unittest.TestCase):
    def test_cbr_table_values_and_effective_date(self):
        rates = parse_cbr_rates(CBR_FIXTURE)
        self.assertEqual({k: v.rate for k, v in rates.items()}, {
            "USD": Decimal("83.2502"), "EUR": Decimal("89.9185"),
            "CNY": Decimal("12.4330")})
        self.assertTrue(all(v.as_of == DAY and v.source == "cbr" for v in rates.values()))

    def test_nominal_normalized_not_assumed_one(self):
        # Synthetic 100-unit quote, separate from the official fixture.
        fixture = CBR_FIXTURE.replace(b"<Nominal>1</Nominal><Value>12,4330", b"<Nominal>100</Nominal><Value>1243,30")
        self.assertEqual(parse_cbr_rates(fixture)["CNY"].rate, Decimal("12.4330"))

    def test_bad_nominal_variants(self):
        for value in (b"0", b"-1", b"1.5", b"NaN", b"", b"bad"):
            with self.subTest(value=value), self.assertRaises(RateError):
                parse_cbr_rates(CBR_FIXTURE.replace(b"<Nominal>1</Nominal>", b"<Nominal>" + value + b"</Nominal>", 1))

    def test_bad_rate_variants(self):
        for value in (b"0", b"-1", b"NaN", b"Infinity", b"", b"83 RUB"):
            with self.subTest(value=value), self.assertRaises(RateError):
                parse_cbr_rates(CBR_FIXTURE.replace(b"83,2502", value, 1))

    def test_invalid_calendar_date_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(CBR_FIXTURE.replace(b"08.12.2026", b"31.02.2026"))

    def test_duplicate_currency_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(CBR_FIXTURE.replace(b"<CharCode>EUR", b"<CharCode>USD"))

    def test_invalid_root_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(CBR_FIXTURE.replace(b"ValCurs", b"Other"))

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.urllib.request.urlopen")
    def test_cbr_request_explicit_effective_date(self, http, _clock):
        http.return_value.__enter__.return_value.read.return_value = CBR_FIXTURE
        self.assertEqual(fetch_cbr_rates()["USD"].rate, Decimal("83.2502"))
        request = http.call_args.args[0]
        self.assertEqual(request.full_url, CBR_URL + "?date_req=08/12/2026")
        self.assertEqual(http.call_args.kwargs["timeout"], 15)

    @patch("currency_rates._today", return_value=DAY)
    def test_supplier_manual_isolation_and_conversion(self, _clock):
        first = RateProvider(manual={"USD": "83.2502"}, as_of=DAY)
        # Supplier-specific rate (2% above CBR) supplied explicitly, no new formula engine.
        second = RateProvider(manual={"USD": "84.915204"}, as_of=DAY)
        self.assertEqual(first.to_rub(Decimal("100"), "USD")[0], Decimal("8325.02"))
        self.assertEqual(second.to_rub(Decimal("100"), "USD")[0], Decimal("8491.52"))
        self.assertEqual(first.get("USD").rate, Decimal("83.2502"))

    def test_ttl_boundary_midnight_moscow(self):
        provider = RateProvider(manual={"USD": "83.2502"}, as_of=DAY)
        with patch("currency_rates._today", return_value="2026-12-10"):
            self.assertEqual(provider.get("USD").as_of, DAY)
        with patch("currency_rates._today", return_value="2026-12-11"):
            with self.assertRaises(RateError):
                provider.get("USD")

    @patch("currency_rates._today", return_value=DAY)
    def test_invalid_manual_numeric_rejected(self, _clock):
        for value in ("0", "-1", "NaN", "Infinity", True):
            with self.subTest(value=value), self.assertRaises(RateError):
                RateProvider(manual={"USD": value}, as_of=DAY).get("USD")

    def test_dated_json_preserves_date_and_expires(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rates.json"
            path.write_text(json.dumps({"USD": {"rate": "83.2502", "date": DAY}}), encoding="utf-8")
            p = RateProvider(source="json", json_path=str(path), allow_network=False)
            with patch("currency_rates._today", return_value=DAY):
                self.assertEqual(p.get("USD").as_of, DAY)
            with patch("currency_rates._today", return_value="2026-12-11"):
                with self.assertRaises(RateError):
                    p.get("USD")

    def test_undated_json_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rates.json"
            for payload in ({"USD": "83.2502"}, {"USD": {"rate": "83.2502"}}):
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(RateError):
                    load_json_rates(str(path))

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.cached_rate", return_value=None)
    @patch("currency_rates.fetch_cbr_rates")
    @patch("currency_rates.store_rates")
    def test_future_cbr_not_applied_or_stored(self, store, fetch, cache, _clock):
        fetch.return_value = {"USD": usd("2026-12-09")}
        with self.assertRaises(RateError):
            RateProvider(source="cbr").get("USD")
        store.assert_not_called()

    @patch("currency_rates._today", return_value="2026-12-11")
    @patch("currency_rates.cached_rate", return_value=None)
    @patch("currency_rates.fetch_cbr_rates")
    @patch("currency_rates.store_rates")
    def test_refetch_does_not_make_old_rate_fresh(self, store, fetch, cache, _clock):
        fetch.return_value = {"USD": usd()}
        with self.assertRaises(RateError):
            RateProvider(source="cbr").get("USD")
        store.assert_not_called()

    @patch("currency_rates.cached_rate", return_value=None)
    @patch("currency_rates.fetch_cbr_rates")
    @patch("currency_rates.store_rates")
    def test_rollover_refreshes_even_within_ttl(self, store, fetch, cache):
        fetch.side_effect = [{"USD": usd()}, {"USD": usd("2026-12-09", rate="84")}]
        p = RateProvider(source="cbr")
        with patch("currency_rates._today", return_value=DAY):
            self.assertEqual(p.get("USD").rate, Decimal("83.2502"))
            self.assertEqual(p.get("USD").rate, Decimal("83.2502"))
        with patch("currency_rates._today", return_value="2026-12-09"):
            self.assertEqual(p.get("USD").rate, Decimal("84"))
        self.assertEqual([x.args[0] for x in fetch.call_args_list], [DAY, "2026-12-09"])

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.cached_rate", return_value=None)
    @patch("currency_rates.fetch_cbr_rates", return_value=parse_cbr_rates(CBR_FIXTURE))
    @patch("currency_rates.store_rates")
    def test_one_fetch_covers_all_three_currencies(self, store, fetch, cache, _clock):
        p = RateProvider(source="cbr")
        self.assertEqual(p.get("USD").rate, Decimal("83.2502"))
        self.assertEqual(p.get("EUR").rate, Decimal("89.9185"))
        self.assertEqual(p.get("CNY").rate, Decimal("12.4330"))
        self.assertEqual(fetch.call_count, 1)

    @patch("currency_rates._today", return_value=DAY)
    def test_legacy_cbr_row_is_not_trusted(self, _clock):
        connect = MagicMock()
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchone.return_value = {
            "currency": "USD", "rate": Decimal("999"), "source": "cbr", "as_of": DAY}
        with patch.dict(sys.modules, {"db": SimpleNamespace(connect=connect)}):
            self.assertIsNone(cached_rate("USD", DAY))
        self.assertEqual(conn.execute.call_args.args[1], ("USD", DAY, CBR_CACHE_SOURCE))
        self.assertIn("source=%s", conn.execute.call_args.args[0])

    @patch("currency_rates._today", return_value=DAY)
    def test_verified_cbr_namespace_roundtrip_contract(self, _clock):
        connect = MagicMock()
        conn = connect.return_value.__enter__.return_value
        with patch.dict(sys.modules, {"db": SimpleNamespace(connect=connect)}):
            store_rates({"USD": usd()}, source="cbr")
            self.assertEqual(conn.execute.call_args.args[1], ("USD", Decimal("83.2502"), CBR_CACHE_SOURCE, DAY))
            conn.execute.return_value.fetchone.return_value = {
                "currency": "USD", "rate": Decimal("83.2502"), "source": CBR_CACHE_SOURCE, "as_of": DAY}
            self.assertEqual(cached_rate("USD", DAY), usd())

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.cached_rate", return_value=usd(source="profinance", rate="100"))
    @patch("currency_rates.fetch_cbr_rates", return_value={"USD": usd()})
    @patch("currency_rates.store_rates")
    def test_synthetic_profinance_not_accepted_as_cbr_cache(self, store, fetch, cache, _clock):
        self.assertEqual(RateProvider(source="cbr").get("USD"), usd())
        fetch.assert_called_once()
        with self.assertRaises(RateError):
            RateProvider(source="profinance")
        # Imported real function is not the patched module attribute.
        with self.assertRaises(RateError):
            store_rates({"USD": usd(source="profinance")}, source="profinance")

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.fetch_cbr_rates")
    def test_future_query_rejected_without_fetch(self, fetch, _clock):
        with self.assertRaises(RateError):
            RateProvider(source="cbr").get("USD", on_date="2026-12-09")
        fetch.assert_not_called()

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.cached_rate", return_value=None)
    @patch("currency_rates.fetch_cbr_rates", return_value={"USD": usd()})
    @patch("currency_rates.store_rates")
    def test_explicit_earlier_query_rejects_later_effective_rate(self, store, fetch, cache, _clock):
        with self.assertRaises(RateError):
            RateProvider(source="cbr").get("USD", on_date="2026-12-07")
        store.assert_not_called()

    @patch("currency_rates._today", return_value=DAY)
    @patch("currency_rates.fetch_cbr_rates")
    def test_no_network_does_not_read_or_fetch_cbr(self, fetch, _clock):
        with patch("currency_rates.cached_rate") as cache:
            with self.assertRaises(RateError):
                RateProvider(source="cbr", allow_network=False).get("USD")
            cache.assert_not_called()
        fetch.assert_not_called()
