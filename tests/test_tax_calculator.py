import unittest
from decimal import Decimal as D

from tax_calculator import calculate_profitability


class ProfitabilityTests(unittest.TestCase):
    def base(self, **overrides):
        args = dict(
            selling_price_incl_vat=D("1220.00"),
            output_vat_rate=D("0.22"),
            procurement_price=D("700.00"),
            procurement_price_includes_vat=False,
            input_vat_rate=None,
            input_vat_recoverable=False,
            direct_costs_ex_vat=D("0"),
            profit_tax_rate=D("0.25"),
        )
        args.update(overrides)
        return calculate_profitability(**args)

    def test_osno_example_separates_commercial_margin_and_net_profit(self):
        result = self.base()
        self.assertEqual(result.revenue_ex_vat, D("1000.00"))
        self.assertEqual(result.output_vat, D("220.00"))
        self.assertEqual(result.profit_before_tax, D("300.00"))
        self.assertEqual(result.estimated_profit_tax, D("75.00"))
        self.assertEqual(result.estimated_net_profit, D("225.00"))
        self.assertEqual(result.commercial_margin_percent, D("30.000"))
        self.assertEqual(result.estimated_net_profitability_percent, D("22.500"))

    def test_recoverable_input_vat_is_excluded_from_cost(self):
        result = self.base(
            procurement_price=D("854.00"),
            procurement_price_includes_vat=True,
            input_vat_rate=D("0.22"),
            input_vat_recoverable=True,
        )
        self.assertEqual(result.procurement_cost_for_profit, D("700.00"))
        self.assertEqual(result.profit_before_tax, D("300.00"))

    def test_nonrecoverable_input_vat_remains_in_cost(self):
        result = self.base(
            procurement_price=D("854.00"),
            procurement_price_includes_vat=True,
            input_vat_rate=D("0.22"),
            input_vat_recoverable=False,
        )
        self.assertEqual(result.procurement_cost_for_profit, D("854.00"))
        self.assertEqual(result.profit_before_tax, D("146.00"))

    def test_unknown_input_vat_rate_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Неизвестна ставка входного НДС"):
            self.base(
                procurement_price=D("854.00"),
                procurement_price_includes_vat=True,
                input_vat_rate=None,
                input_vat_recoverable=True,
            )

    def test_nonrecoverable_input_vat_does_not_require_rate_for_cost_basis(self):
        result = self.base(
            procurement_price=D("854.00"),
            procurement_price_includes_vat=True,
            input_vat_rate=None,
            input_vat_recoverable=False,
        )
        self.assertEqual(result.procurement_cost_for_profit, D("854.00"))

    def test_vat_treatment_flags_must_be_explicit_booleans(self):
        with self.assertRaisesRegex(ValueError, "должен быть bool"):
            self.base(procurement_price_includes_vat="false")
        with self.assertRaisesRegex(ValueError, "должен быть bool или None"):
            self.base(
                procurement_price_includes_vat=True,
                input_vat_recoverable="false",
            )

    def test_unknown_recovery_status_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Неизвестен статус возмещения"):
            self.base(
                procurement_price=D("854.00"),
                procurement_price_includes_vat=True,
                input_vat_rate=D("0.22"),
                input_vat_recoverable=None,
            )

    def test_owner_three_vat_scenarios_net_and_gross_quotes(self):
        for rate, payment, balance in (("0","100000","26400"),("0.05","105000","21400"),("0.22","122000","4400")):
            for includes_vat in (False, True):
                with self.subTest(rate=rate, includes_vat=includes_vat):
                    r = self.base(selling_price_incl_vat=D("146400"),
                        procurement_price=D(payment if includes_vat else "100000"),
                        procurement_price_includes_vat=includes_vat,
                        input_vat_rate=D(rate), input_vat_recoverable=True)
                    self.assertEqual(r.supplier_payment, D(payment))
                    self.assertEqual(r.procurement_ex_vat, D("100000"))
                    self.assertEqual(r.output_vat, D("26400"))
                    self.assertEqual(r.input_vat, D(payment)-D("100000"))
                    self.assertEqual(r.estimated_vat_balance, D(balance))
                    self.assertEqual(r.estimated_net_profit, D("15000"))
                    self.assertEqual(r.commercial_margin_percent, D("16.67"))
                    self.assertEqual(r.estimated_net_profitability_percent, D("12.50"))
                    self.assertTrue(r.tax_data_complete)

    def test_unknown_rate_is_not_no_vat(self):
        r = self.base()
        self.assertFalse(r.tax_data_complete)
        self.assertIsNone(r.estimated_vat_balance)

    def test_nonrecoverable_exclusive_quote_includes_charged_vat_in_cost(self):
        r = self.base(procurement_price=D("700"), input_vat_rate=D("0.05"),
                      input_vat_recoverable=False)
        self.assertEqual(r.supplier_payment, D("735"))
        self.assertEqual(r.procurement_cost_for_profit, D("735"))
        self.assertEqual(r.estimated_vat_balance, D("220"))

    def test_loss_does_not_create_negative_estimated_profit_tax(self):
        result = self.base(procurement_price=D("1200.00"))
        self.assertEqual(result.profit_before_tax, D("-200.00"))
        self.assertEqual(result.estimated_profit_tax, D("0.00"))
        self.assertEqual(result.estimated_net_profit, D("-200.00"))

    def test_direct_costs_reduce_pre_tax_and_net_profit(self):
        result = self.base(direct_costs_ex_vat=D("100.00"))
        self.assertEqual(result.profit_before_tax, D("200.00"))
        self.assertEqual(result.estimated_profit_tax, D("50.00"))
        self.assertEqual(result.estimated_net_profit, D("150.00"))

    def test_zero_and_invalid_rates_are_rejected(self):
        with self.assertRaises(ValueError):
            self.base(output_vat_rate=D("1"))
        with self.assertRaises(ValueError):
            self.base(profit_tax_rate=D("1.1"))

    def test_recoverable_input_vat_is_not_removed_if_purchase_price_excludes_vat(self):
        result = self.base(
            procurement_price=D("700.00"),
            procurement_price_includes_vat=False,
            input_vat_rate=D("0.22"),
            input_vat_recoverable=True,
        )
        self.assertEqual(result.procurement_cost_for_profit, D("700.00"))



class MinimumSalePriceTests(unittest.TestCase):
    def floor(self, rate="0", **kwargs):
        from tax_calculator import minimum_sale_price
        args = dict(procurement_price=D("100000"), procurement_price_includes_vat=True,
                    input_vat_rate=D(rate), input_vat_recoverable=True)
        args.update(kwargs)
        return minimum_sale_price(**args)

    def test_equal_supplier_payment_owner_baseline(self):
        for rate, expected in (("0","122000.00"),("0.05","116190.48"),("0.22","100000.00")):
            with self.subTest(rate=rate):
                self.assertEqual(self.floor(rate), D(expected))

    def test_one_cent_below_floor_is_not_admissible(self):
        from fractions import Fraction
        for rate in ("0","0.05","0.22"):
            exact = Fraction(100000) / (1 + Fraction(D(rate))) * Fraction(D("1.22"))
            floor = self.floor(rate)
            self.assertGreaterEqual(Fraction(floor), exact)
            self.assertLess(Fraction(floor-D("0.01")), exact)

    def test_nonrecoverable_vat_and_expenses(self):
        self.assertEqual(self.floor("0.05", input_vat_recoverable=False), D("122000"))
        self.assertEqual(self.floor("0", direct_costs_ex_vat=D("1000")), D("123220"))

    def test_margin_floor(self):
        self.assertEqual(self.floor("0", min_margin_percent=D("10")), D("135555.56"))

    def test_unknown_tax_data_rejected(self):
        for overrides in ({"input_vat_rate":None},{"input_vat_recoverable":None},
                          {"procurement_price_includes_vat":None}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.floor(**overrides)

    def test_exclusive_quote(self):
        self.assertEqual(self.floor("0.05", procurement_price_includes_vat=False), D("122000"))
        self.assertEqual(self.floor("0.05", procurement_price_includes_vat=False,
                                   input_vat_recoverable=False), D("128100"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
