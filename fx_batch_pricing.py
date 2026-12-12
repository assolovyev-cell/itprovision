"""Расчёт кандидата из исходного receipt. Контекст не активирует цену."""
from datetime import datetime, timezone
from decimal import Decimal

from db import connect, jsonb, require_test_target
from finance_pricing import financial_decision
from fx_writer_context_candidate import _digest
from pricing import _load_candidates, financial_snapshot


def stage_batch_price(master_id, *, locked_connection=None):
    require_test_target()
    with (connect(purpose="integration", repeatable_read=True) if locked_connection is None
          else locked_connection) as conn:
        now = datetime.now(timezone.utc)
        decision, reports, receipts = load_batch_decision(conn, master_id, now, lock=locked_connection is None)
        if decision is None:
            return None
        parsed = financial_snapshot(decision)
        candidate = decision["candidate"]
        receipt = receipts[decision["row"]["price_id"]]
        report = decision["financial_report"]
        rule = decision["rule"]
        context = conn.execute("""
            INSERT INTO public.pricing_calculations(master_product_id,currency,status,
              selected_offer_id,selected_supplier_id,procurement_price,retail_price,rule_id,explanation)
            VALUES (%s,'RUB','calculated',%s,%s,%s,%s,%s,%s) RETURNING id
        """, (master_id,candidate.offer_id,candidate.supplier_id,candidate.procurement_price,
              decision["retail"],rule["id"],jsonb({"financial_snapshot_v2": parsed,"offers": reports}))).fetchone()
        conn.execute("""
            INSERT INTO fx.fx_calculation_contexts(calculation_id,master_product_id,sale_currency,offer_id,
                supplier_id,procurement_snapshot_id,comparable_cost,retail_price,margin_percent,min_margin_percent,
                input_digest,rule_digest,tax_basis_digest,dependency_digest)
            VALUES (%s,%s,'RUB',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (context["id"],master_id,candidate.offer_id,candidate.supplier_id,receipt["procurement_snapshot_id"],
              Decimal(report["costs"]["economic_procurement"]),decision["retail"],
              Decimal(report["profitability"]["commercial_margin_percent"]),rule.get("min_margin_percent") or Decimal(0),
              _digest(parsed),_digest(parsed["commercial"]["rule"]),_digest(report["tax_profiles"]),
              batch_dependency_digest(receipt,decision["row"])))
        return context["id"]


def load_batch_decision(conn, master_id, now, *, lock=False):
    """Финансовый ввод получается из актуальных строк БД без метаданных вызывающей стороны."""
    lock_clause = "FOR SHARE OF c,ptr,profile,version,o,p,live,s" if lock else ""
    receipt_rows = conn.execute(f"""
        SELECT r.*, c.legacy_price_id, s.digest AS batch_digest
          FROM fx.fx_procurement_receipts r
          JOIN fx.fx_batch_imports b ON b.run_id=r.sync_run_id
          JOIN fx.fx_batch_sources s ON s.digest=b.digest AND s.accepted
          JOIN fx.fx_offer_price_current c ON c.procurement_snapshot_id=r.procurement_snapshot_id
               AND c.generation=r.generation AND c.state='UNKNOWN'
          JOIN fx.supplier_fx_profile_current ptr ON ptr.version_id=r.profile_version_id
          JOIN fx.supplier_fx_profiles profile ON profile.id=ptr.profile_id AND profile.enabled
          JOIN fx.supplier_fx_profile_versions version ON version.id=ptr.version_id
          JOIN public.supplier_offers o ON o.id=r.offer_id
          JOIN public.supplier_products p ON p.id=o.supplier_product_id
          JOIN public.supplier_offer_prices live ON live.id=c.legacy_price_id
         WHERE p.master_product_id=%s AND live.observed_at=r.observed_at
           AND live.amount=round(r.raw_amount,6) AND live.currency='RUB'
           AND r.original_currency='RUB' AND version.formula_type='IDENTITY'
           AND version.exposure_kind='PURE_RUB'
           AND r.observed_at<=%s AND r.observed_at>%s-make_interval(secs=>version.ttl_seconds)
         ORDER BY r.offer_id,r.price_type
         {lock_clause}
    """, (master_id, now, now)).fetchall()
    receipts = {r["legacy_price_id"]: r for r in receipt_rows}
    _, meta = _load_candidates(conn, master_id, now)
    selected = [(row | {"batch_raw_amount": receipts[row["price_id"]]["raw_amount"],
                        "batch_receipt_digest": receipts[row["price_id"]]["batch_digest"]}, candidate)
                for row, candidate in meta if row["price_id"] in receipts and candidate.stock_fresh]
    decision, reports = financial_decision(conn, master_id, selected, now)
    return decision, reports, receipts


def batch_dependency_digest(receipt, row):
    stock_fields = ("stock_quantity","stock_observed_at","stock_latest_at","stock_qualitative",
                    "quantity_is_lower_bound","reliability_score","supplier_priority")
    return _digest({"receipt":receipt["id"],"generation":receipt["generation"],
                    "profile":receipt["profile_version_id"],"digest":receipt["batch_digest"],
                    "stock":{key:str(row.get(key)) for key in stock_fields}})
