import unittest
from decimal import Decimal as D
from pricing import OfferCandidate, calculate_score, calculate_retail_price, select_rule

class PricingTests(unittest.TestCase):
    def test_percentage_fixed_markup_and_rounding(self):
        rule={"markup_percent":D("10"),"fixed_markup":D("5"),"rounding_mode":"ceil","rounding_step":D("10")}
        self.assertEqual(calculate_retail_price(D("100"),rule),D("120"))

    def test_minimum_gross_margin(self):
        rule={"markup_percent":D("10"),"min_margin_percent":D("25"),"rounding_step":D("1"),"rounding_mode":"ceil"}
        self.assertEqual(calculate_retail_price(D("100"),rule),D("134"))

    def test_rrc_is_hard_floor(self):
        rule={"markup_percent":D("5"),"rounding_step":D("10"),"rounding_mode":"floor"}
        self.assertEqual(calculate_retail_price(D("100"),rule,must_keep_rrc=True,rrp=D("137")),D("140"))

    def test_missing_rrc_blocks_calculation(self):
        with self.assertRaises(ValueError):
            calculate_retail_price(D("100"),{},must_keep_rrc=True,rrp=None)

    def test_hierarchy_specificity_beats_priority(self):
        chosen=select_rule([
            {"id":1,"scope_type":"global","priority":1},
            {"id":2,"scope_type":"supplier","priority":1},
            {"id":3,"scope_type":"product","priority":999},
        ])
        self.assertEqual(chosen["id"],3)

    def test_unknown_stock_is_not_scored_as_zero(self):
        rows=[OfferCandidate(1,1,"a","RUB",D("100"),None,False),
              OfferCandidate(2,2,"b","RUB",D("110"),D("5"),True)]
        scored=calculate_score(rows)
        self.assertNotIn("stock", scored[0][1] if scored[0][2].offer_id==1 else scored[1][1])

    def test_cheapest_offer_wins_equal_other_factors(self):
        rows=[OfferCandidate(1,1,"a","RUB",D("120"),D("10"),True,D("2"),D("0.5")),
              OfferCandidate(2,2,"b","RUB",D("100"),D("10"),True,D("2"),D("0.5"))]
        self.assertEqual(calculate_score(rows)[0][2].offer_id,2)

    def test_currency_comparison_is_caller_scoped(self):
        rows=[OfferCandidate(1,1,"a","RUB",D("100")),OfferCandidate(2,2,"b","USD",D("2"))]
        self.assertEqual({x[2].currency for x in calculate_score(rows)},{"RUB","USD"})

if __name__=="__main__": unittest.main(verbosity=2)


class HalfEvenRoundingTests(unittest.TestCase):
    def test_nearest_tie_rounds_to_even_step_index(self):
        rule={"markup_percent":D("0"),"rounding_mode":"nearest","rounding_step":D("1")}
        self.assertEqual(calculate_retail_price(D("10.50"),rule),D("10.00"))
        self.assertEqual(calculate_retail_price(D("11.50"),rule),D("12.00"))

    def test_nearest_non_tie_rounds_to_closest_step(self):
        rule={"markup_percent":D("0"),"rounding_mode":"nearest","rounding_step":D("1")}
        self.assertEqual(calculate_retail_price(D("10.49"),rule),D("10.00"))
        self.assertEqual(calculate_retail_price(D("10.51"),rule),D("11.00"))

    def test_half_even_respects_non_integer_step(self):
        rule={"markup_percent":D("0"),"rounding_mode":"nearest","rounding_step":D("0.05")}
        self.assertEqual(calculate_retail_price(D("1.025"),rule),D("1.00"))
        self.assertEqual(calculate_retail_price(D("1.075"),rule),D("1.10"))
