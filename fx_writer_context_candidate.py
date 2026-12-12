"""Изолированное формирование Calculation Context без активации/допуска."""
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json

from db import connect, require_test_target
from finance_pricing import financial_decision
from pricing import _load_candidates, financial_snapshot


def _digest(document):
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return sha256(encoded).hexdigest()


def stage_calculation_context(calculation_id):
    require_test_target()
    now = datetime.now(timezone.utc)
    with connect(purpose="integration", repeatable_read=True) as conn:
        record = conn.execute("""
            SELECT pc.master_product_id,pc.selected_offer_id,pc.selected_supplier_id,pc.currency,
                   pc.procurement_price,pc.retail_price,pc.rule_id,pc.explanation,
                   receipt.id AS receipt_id,receipt.payload_digest,receipt.generation,
                   receipt.raw_amount,receipt.procurement_snapshot_id,receipt.profile_version_id
            FROM public.pricing_calculations pc
            JOIN public.supplier_offers o ON o.id=pc.selected_offer_id
            JOIN fx.fx_offer_price_current c ON c.offer_id=o.id
            JOIN fx.fx_procurement_receipts receipt ON receipt.procurement_snapshot_id=c.procurement_snapshot_id
                 AND receipt.generation=c.generation AND receipt.price_type=c.price_type
                 AND receipt.offer_id=o.id AND receipt.supplier_id=pc.selected_supplier_id
            JOIN fx.supplier_fx_profile_current ptr ON ptr.version_id=receipt.profile_version_id
            JOIN fx.supplier_fx_profiles profile ON profile.id=ptr.profile_id AND profile.enabled
            JOIN fx.supplier_fx_profile_versions version ON version.id=ptr.version_id
            JOIN public.supplier_offer_prices live ON live.id=c.legacy_price_id AND live.offer_id=o.id
                 AND live.price_type=c.price_type AND live.observed_at=receipt.observed_at
            WHERE pc.id=%s AND pc.status='calculated' AND pc.currency='RUB' AND c.state='UNKNOWN'
              AND live.currency='RUB' AND live.amount=receipt.raw_amount
              AND receipt.observed_at<=%s AND receipt.observed_at>%s-make_interval(secs=>version.ttl_seconds)
              AND pc.created_at>=receipt.observed_at
            FOR SHARE OF pc,o,c,ptr,profile,version,live
        """, (calculation_id, now, now)).fetchall()
        if len(record) != 1:
            return False
        row = record[0]
        master = row["master_product_id"]
        _, meta = _load_candidates(conn, master, now)
        decision, _ = financial_decision(conn, master, meta, now)
        if decision is None:
            return False
        chosen = decision["candidate"]
        proof = financial_snapshot(decision)
        if ((chosen.offer_id, chosen.supplier_id) != (row["selected_offer_id"],row["selected_supplier_id"])
            or row["raw_amount"] != chosen.procurement_price or row["procurement_price"] != chosen.procurement_price
            or row["retail_price"] != decision["retail"] or row["rule_id"] != decision["rule"]["id"]
            or row["explanation"].get("financial_snapshot_v2") != proof):
            return False
        report = decision["financial_report"]
        dependency = {"receipt": row["receipt_id"], "digest": row["payload_digest"],
                      "generation": row["generation"], "profile_version": row["profile_version_id"]}
        # Запись контекста не меняет указатель active, scope или состояние закупки.
        return conn.execute("""
            INSERT INTO fx.fx_calculation_contexts(calculation_id,master_product_id,sale_currency,offer_id,
                supplier_id,procurement_snapshot_id,comparable_cost,retail_price,margin_percent,min_margin_percent,
                input_digest,rule_digest,tax_basis_digest,dependency_digest)
            VALUES (%s,%s,'RUB',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(calculation_id) DO NOTHING
        """, (calculation_id,master,chosen.offer_id,chosen.supplier_id,row["procurement_snapshot_id"],
              Decimal(report["costs"]["economic_procurement"]),decision["retail"],
              Decimal(report["profitability"]["commercial_margin_percent"]),
              decision["rule"].get("min_margin_percent") or Decimal(0),_digest(proof),
              _digest(proof["commercial"]["rule"]),_digest(report["tax_profiles"]),_digest(dependency))).rowcount == 1
