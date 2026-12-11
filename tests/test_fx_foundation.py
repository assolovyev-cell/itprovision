"""DFX-01–10: исходные RED-проверки, с фиксированными часами для кэша."""
import unittest
from decimal import Decimal
from unittest.mock import patch
from currency_rates import Rate, RateError, RateProvider, parse_cbr_rates


def xml(date='20.08.2026', nominal='1', value='100'):
    attr = f' Date="{date}"' if date is not None else ''
    return f'<ValCurs{attr}><Valute><CharCode>USD</CharCode><Nominal>{nominal}</Nominal><Value>{value}</Value></Valute></ValCurs>'.encode()


class FXRed(unittest.TestCase):
    def test_explicit_cbr_date_preserved(self):
        self.assertEqual(parse_cbr_rates(xml())['USD'].as_of, '2026-08-20')

    def test_missing_cbr_date_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(xml(date=None))

    def test_invalid_nominal_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(xml(nominal='bad'))

    def test_negative_rate_rejected(self):
        with self.assertRaises(RateError):
            parse_cbr_rates(xml(value='-100'))

    @patch('currency_rates._today', return_value='2026-08-24')
    def test_expired_manual_rate_rejected(self, _):
        with self.assertRaises(RateError):
            RateProvider(manual={'USD': {'rate': '100', 'date': '2026-08-20'}}).get('USD')

    @patch('currency_rates._today', return_value='2026-08-24')
    def test_undated_manual_rate_rejected(self, _):
        with self.assertRaises(RateError):
            RateProvider(manual={'USD': '100'}).get('USD')

    @patch('currency_rates._today', return_value='2026-08-24')
    def test_future_manual_rate_rejected(self, _):
        with self.assertRaises(RateError):
            RateProvider(manual={'USD': {'rate': '100', 'date': '2026-08-25'}}).get('USD')

    @patch('currency_rates._today', return_value='2026-08-20')
    @patch('currency_rates.store_rates')
    @patch('currency_rates.fetch_cbr_rates')
    @patch('currency_rates.cached_rate')
    def test_cbr_cache_not_other_source(self, cache, fetch, store, _clock):
        cache.side_effect=lambda code, date: Rate(code, Decimal('120'), 'other_supplier', date)
        fetch.return_value={'USD': Rate('USD', Decimal('100'), 'cbr', '2026-08-20')}
        p=RateProvider(source='cbr', as_of='2026-08-20')
        self.assertEqual(p.get('USD').source, 'cbr')

    @patch('currency_rates._today', return_value='2026-08-20')
    @patch('currency_rates.store_rates')
    @patch('currency_rates.fetch_cbr_rates')
    @patch('currency_rates.cached_rate')
    def test_partial_cache_does_not_hide_cny(self, cache, fetch, store, _clock):
        cache.side_effect=lambda code, date: Rate(code, Decimal('100'), 'cbr', date) if code=='USD' else None
        fetch.return_value={'CNY': Rate('CNY', Decimal('12'), 'cbr', '2026-08-20')}
        self.assertEqual(RateProvider(source='cbr', as_of='2026-08-20').get('CNY').rate, Decimal('12'))

    def test_rub_identity(self):
        self.assertEqual(RateProvider().get('RUB').rate, Decimal(1))
