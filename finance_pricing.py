"""Financial qualification for Pricing and Publisher. Foreign currency stays gated."""
from dataclasses import asdict, replace
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

from currency_rates import CBR_CACHE_SOURCE, MOSCOW, Rate, RateError, _validate_rate
from fx_controls import calculation_rate, convert_to_rub
from finance_profiles import CompanyTreatment, SupplierTreatment, active_profile, finance_schema_available
from tax_calculator import calculate_profitability, minimum_sale_price, purchase_amounts

D = Decimal
CENT = D("0.01")


def money(value):
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def json_amounts(values):
    return {key: str(value) if isinstance(value, Decimal) else value for key, value in values.items()}


def reference_fx(conn, currency, now):
    """Read the existing verified daily cache. This is not a market release vector."""
    when = now.astimezone(MOSCOW).date()
    record = conn.execute("""SELECT rate,as_of FROM currency_rates
      WHERE currency=%s AND source=%s AND as_of<=%s ORDER BY as_of DESC LIMIT 1""",
      (currency, CBR_CACHE_SOURCE, when)).fetchone()
    if not record:
        return None
    try:
        rate = _validate_rate(Rate(currency, record["rate"], "cbr", record["as_of"].isoformat()),
                              currency, source="cbr", requested_date=when.isoformat())
        applied = calculation_rate(rate.rate)
    except (RateError, ArithmeticError, TypeError, ValueError):
        return None
    return {"source": rate.source, "as_of": rate.as_of, "original_rate": str(rate.rate),
            "calculation_rate": str(applied), "observation_origin": "verified_cache",
            "original_rate_is_cache_value": True, "usable_for_publication": False}


def prepare_offer(conn, row, candidate, company, supplier, now):
    evidence = (row.get("import_evidence") or {}).get("prices", {}).get(row["procurement_price_type"])
    observation = (row.get("legacy_price_evidence") or {}).get(row["procurement_price_type"])
    original = evidence or observation or {"source_amount": str(candidate.procurement_price),
                                           "currency": candidate.currency}
    fx = None
    blocked = []
    internal = {"offer_id": candidate.offer_id, "original_price": original}
    if evidence:
        internal["source_snapshot"] = {
            "sha256": row["import_evidence"].get("snapshot_sha256"),
            "observed_at": row["import_evidence"].get("observed_at"),
        }
    preserved = row.get("adapter_code") == "ocs" or bool(
        evidence and evidence.get("currency") == candidate.currency
        and evidence.get("source_amount") and D(evidence["source_amount"]) == candidate.procurement_price)
    if candidate.currency != "RUB":
        fx = reference_fx(conn, candidate.currency, now)
        internal["fx_reference"] = fx
        if not fx:
            blocked.append("fx_reference_missing_or_stale")
        blocked.append("fx_market_policy_not_confirmed")
    elif not preserved:
        blocked.append("fx_source_provenance_unknown")
    procurement_rub = candidate.procurement_price
    batch_raw = row.get("batch_raw_amount")
    if batch_raw is not None and candidate.currency == "RUB":
        procurement_rub = money(batch_raw)
        internal["original_price"] = {"source_amount": str(batch_raw), "currency": "RUB"}
        internal["batch_receipt"] = row["batch_receipt_digest"]
    if candidate.currency != "RUB" and fx:
        procurement_rub, _ = convert_to_rub(procurement_rub, fx["original_rate"])
    if company is None:
        blocked.append("company_tax_profile_missing")
    if supplier is None:
        blocked.append("supplier_tax_profile_missing")
    if candidate.currency != "RUB" and not fx or not preserved:
        if not preserved and candidate.currency != "RUB":
            blocked.append("fx_source_provenance_unknown")
        return internal, blocked, None
    if company is None or supplier is None:
        return internal, blocked, None
    co = CompanyTreatment.model_validate(company["treatment"])
    su = SupplierTreatment.model_validate(supplier["treatment"])
    if (row.get("vat_percent") is not None and row["vat_percent"] != su.input_vat_rate * 100
            or evidence and evidence.get("vat_included") is not None
            and evidence["vat_included"] is not su.price_includes_vat):
        blocked.append("supplier_tax_observation_conflict")
        return internal, blocked, None

    with localcontext() as ctx:
        ctx.prec = 80
        payment, base, vat, deductible, economic = purchase_amounts(
            procurement_rub, su.price_includes_vat, su.input_vat_rate, su.input_vat_recoverable)
        gross_equivalent = economic * (1 + co.output_vat_rate)
    internal["costs"] = json_amounts(dict(supplier_payment=money(payment), procurement_ex_vat=money(base),
        input_vat=money(vat), deductible_input_vat=money(deductible),
        economic_procurement=money(economic), gross_cost_floor=minimum_sale_price(
            procurement_price=procurement_rub, procurement_price_includes_vat=su.price_includes_vat,
            input_vat_rate=su.input_vat_rate, input_vat_recoverable=su.input_vat_recoverable,
            output_vat_rate=co.output_vat_rate), gross_cost_equivalent=money(gross_equivalent)))
    internal["tax_profiles"] = {
        "company": co.model_dump(mode="json") | {"version": company["version"]},
        "supplier": su.model_dump(mode="json") | {"version": supplier["version"]},
    }
    return internal, blocked, (economic, gross_equivalent, procurement_rub, co, su)


def financial_decision(conn, master_id, meta, now, *, manual_price=None, all_required=False):
    from pricing import _rule_for, calculate_retail_price, calculate_score
    if not meta:
        return None, []
    active = finance_schema_available(conn)
    company = active_profile(conn, "company", now) if active else None
    suppliers = {}
    ready, reports = {}, []
    # Keep a qualitative observation eligible, without treating it as a numeric stock.
    stocked = [(row, candidate) for row, candidate in meta
               if candidate.stock_fresh and (candidate.qualitative_stock or
                  candidate.stock_quantity is not None and candidate.stock_quantity > 0)]
    for row, candidate in stocked or meta:
        if candidate.supplier_id not in suppliers:
            suppliers[candidate.supplier_id] = (
                active_profile(conn, f"supplier:{candidate.supplier_id}", now) if active else None)
        try:
            report, blocked, prepared = prepare_offer(conn, row, candidate, company, suppliers[candidate.supplier_id], now)
        except (ValueError, ArithmeticError, TypeError, KeyError):
            report, blocked, prepared = {"offer_id": candidate.offer_id}, ["invalid_financial_inputs"], None
        report["blocks"] = blocked
        reports.append(report)
        if not blocked:
            ready[candidate.offer_id] = (row, candidate, report, prepared)
    ranking = calculate_score([replace(c, procurement_price=inputs[0]) for _, c, _, inputs in ready.values()])
    if all_required and len(ready) != len(meta):
        return None, reports
    for score, parts, scored in ranking:
        row, candidate, report, (_, gross, amount, co, su) = ready[scored.offer_id]
        rule = _rule_for(conn, master_id, row, "RUB", now)
        if rule is None:
            report["blocks"].append("pricing_rule_missing")
            continue
        try:
            floor = minimum_sale_price(procurement_price=amount, procurement_price_includes_vat=su.price_includes_vat,
                input_vat_rate=su.input_vat_rate, input_vat_recoverable=su.input_vat_recoverable,
                output_vat_rate=co.output_vat_rate, min_margin_percent=rule.get("min_margin_percent") or D(0),
                direct_costs_ex_vat=co.direct_costs_ex_vat)
            report["minimum_sale_price"] = str(floor)
            guarded = dict(rule, min_price=max(floor, rule.get("min_price") or D(0)))
            if manual_price is not None:
                if manual_price < guarded["min_price"] or (rule.get("max_price") is not None and manual_price > rule["max_price"]):
                    raise ValueError("manual_price_outside_limits")
                guarded.update(min_price=manual_price, max_price=manual_price)
            retail = calculate_retail_price(gross, guarded, must_keep_rrc=candidate.must_keep_rrc, rrp=candidate.rrp)
            profit = calculate_profitability(selling_price_incl_vat=retail, output_vat_rate=co.output_vat_rate,
                procurement_price=amount, procurement_price_includes_vat=su.price_includes_vat,
                input_vat_rate=su.input_vat_rate, input_vat_recoverable=su.input_vat_recoverable,
                direct_costs_ex_vat=co.direct_costs_ex_vat, profit_tax_rate=co.profit_tax_rate)
        except (ValueError, ArithmeticError):
            report["blocks"].append("unsafe_manual_price" if manual_price is not None else "commercial_limits_conflict")
            continue
        report["profitability"] = json_amounts(asdict(profit))
        return dict(score=score, parts=parts, candidate=candidate, row=row, rule=rule,
                    retail=retail, financial_report=report), reports
    return None, reports
