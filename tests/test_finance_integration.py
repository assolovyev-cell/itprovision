from datetime import date, datetime, timezone
from decimal import Decimal as D
import unittest
from unittest.mock import patch

from finance_pricing import prepare_offer, financial_decision, reference_fx
from finance_profiles import SupplierTreatment
from pricing import OfferCandidate

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
COMPANY = {"version": "osno-1", "treatment": {"output_vat_rate": "0.22", "profit_tax_rate": "0.25"}}
RULE = {"id": 2, "scope_type": "global", "markup_percent": D(0), "min_margin_percent": D(0),
        "rounding_mode": "floor", "rounding_step": D("0.01")}
ROW = {"procurement_price_type": "order", "adapter_code": "ocs", "vat_percent": None}


def supplier(rate, deductible=True, included=True):
    return {"version": "invoice", "treatment": {"input_vat_rate": rate, "price_includes_vat": included,
             "input_vat_recoverable": deductible, "deduction_evidence": "verified-document" if deductible else None}}


def offer(n=1, currency="RUB"):
    return OfferCandidate(n, n, "synthetic", currency, D("100000"), D(2), True)


class FinanceIntegrationTests(unittest.TestCase):
    def test_owner_equal_payment_scenarios(self):
        for rate, deductible, gross, economic in (("0", False, "122000.00", "100000.00"),
                ("0.05", True, "116190.48", "95238.10"), ("0.22", True, "100000.00", "81967.21")):
            with self.subTest(rate=rate):
                report, blocks, _ = prepare_offer(None, ROW, offer(), COMPANY, supplier(rate, deductible), NOW)
                self.assertEqual(blocks, [])
                self.assertEqual(report["costs"]["supplier_payment"], "100000.00")
                self.assertEqual(report["costs"]["gross_cost_floor"], gross)
                self.assertEqual(report["costs"]["economic_procurement"], economic)

    def test_unknown_or_contradictory_tax_never_qualifies(self):
        self.assertIn("supplier_tax_profile_missing", prepare_offer(None, ROW, offer(), COMPANY, None, NOW)[1])
        self.assertIn("supplier_tax_observation_conflict",
                      prepare_offer(None, dict(ROW, vat_percent=D(22)), offer(), COMPANY, supplier("0.05"), NOW)[1])
        with self.assertRaises(ValueError):
            SupplierTreatment(input_vat_rate="0.22", price_includes_vat=True, input_vat_recoverable=True)

    def test_priority_uses_economic_cost_and_manual_price_guards(self):
        profiles = {"company": COMPANY, "supplier:1": supplier("0", False), "supplier:2": supplier("0.22")}
        with patch("finance_pricing.finance_schema_available", return_value=True), patch(
                "finance_pricing.active_profile", side_effect=lambda _, scope, now: profiles[scope]), patch(
                "pricing._rule_for", return_value=RULE):
            decision, _ = financial_decision(None, 1, [(ROW, offer(1)), (ROW, offer(2))], NOW)
            self.assertEqual(decision["candidate"].offer_id, 2)
            self.assertEqual(decision["retail"], D("100000.00"))
            decision, rows = financial_decision(None, 1, [(ROW, offer(2))], NOW, manual_price=D("99999.99"))
            self.assertIsNone(decision)
            self.assertIn("unsafe_manual_price", rows[0]["blocks"])
            decision, _ = financial_decision(None, 1, [(ROW, offer(2))], NOW, manual_price=D("125000.00"))
            self.assertEqual(decision["financial_report"]["profitability"]["estimated_net_profit"], "15368.85")

    def test_reference_rate_rounds_but_foreign_offer_stays_blocked(self):
        from unittest.mock import Mock
        conn = Mock()
        conn.execute.return_value.fetchone.return_value = {"rate": D("92.123450"), "as_of": date(2026, 12, 11)}
        with patch("currency_rates._today", return_value="2026-12-11"):
            self.assertEqual(reference_fx(conn, "USD", NOW)["calculation_rate"], "92.1234")
            report, blocked, _ = prepare_offer(conn, ROW, offer(currency="USD"), COMPANY, supplier("0.22"), NOW)
            self.assertIn("fx_market_policy_not_confirmed", blocked)
            self.assertEqual(report["fx_reference"]["original_rate"], "92.123450")
            self.assertFalse(report["fx_reference"]["usable_for_publication"])
            conn.execute.return_value.fetchone.return_value["as_of"] = date(2026, 12, 8)
            self.assertIsNone(reference_fx(conn, "USD", NOW))
