import unittest
from decimal import Decimal as D
from pricing import calculate_retail_price as price

class CommercialConstraints(unittest.TestCase):
    def test_margin_max_conflict(self):
        with self.assertRaises(ValueError): price(100,dict(min_margin_percent=20,max_price=110))
    def test_floor_corrected(self):
        self.assertEqual(price(100,dict(min_margin_percent=20,rounding_step=10,rounding_mode='floor')),D(130))
    def test_rrp_max_conflict(self):
        with self.assertRaises(ValueError): price(100,dict(max_price=110),must_keep_rrc=True,rrp=130)
    def test_exact_margin(self):
        self.assertEqual(price(100,dict(min_margin_percent=20)),D(125))
    def test_reversed_bounds(self):
        with self.assertRaises(ValueError): price(100,dict(min_price=130,max_price=120))
    def test_missing_rrp(self):
        for rrp in (None,0,-1,'NaN','Infinity'):
            with self.subTest(rrp=rrp), self.assertRaises(ValueError): price(100,{},must_keep_rrc=True,rrp=rrp)
    def test_nearest_legal_step(self):
        self.assertEqual(price(100,dict(markup_percent=29,max_price=129,rounding_step=10)),D(120))
    def test_no_legal_step(self):
        with self.assertRaises(ValueError): price(100,dict(min_margin_percent=20,max_price=129,rounding_step=10))
    def test_invalid_inputs(self):
        for cost,rule in [(0,{}),(-1,{}),('NaN',{}),('Infinity',{}),(100,dict(min_margin_percent=100)),(100,dict(min_margin_percent=-1)),(100,dict(rounding_step=0)),(100,dict(markup_percent='NaN')),(100,dict(max_price='Infinity')),(100,dict(rounding_mode='bad'))]:
            with self.subTest(cost=cost,rule=rule), self.assertRaises(ValueError): price(cost,rule)
    def test_cent_precision(self):
        self.assertEqual(price('100.001',dict(rounding_step='0.001')),D('100.01'))
    def test_subcent_step_uses_cent_multiple(self):
        self.assertEqual(price('100.001',dict(rounding_step='0.006')),D('100.02'))
    def test_zero_margin_no_loss(self):
        self.assertEqual(price(100,dict(markup_percent=-10)),D(100))
    def test_db_overflow(self):
        with self.assertRaises(ValueError): price('99999999999999.999999',{})
    def test_exact_rational_margin(self):
        p=price('100',dict(min_margin_percent='33.33333',rounding_step='0.01'))
        self.assertGreaterEqual(p*D('0.6666667'),D(100))
        self.assertLess((p-D('.01'))*D('0.6666667'),D(100))
    def test_rounding_modes(self):
        for mode,expected in [('ceil','105.02'),('nearest','105.01'),('floor','105.01')]:
            with self.subTest(mode=mode): self.assertEqual(price('100',dict(fixed_markup='5.014',rounding_step='.01',rounding_mode=mode)),D(expected))
    def test_float_wire_precision_rejects_loss(self):
        with self.assertRaises(ValueError): price('99999999999999.99',dict(rounding_step='.01'))
