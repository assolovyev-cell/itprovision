"""ITProvision 0.5.0: deterministic supplier selection and explainable pricing."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

D = Decimal
WEIGHTS = {"price": D("0.50"), "stock": D("0.25"), "delivery": D("0.15"), "reliability": D("0.10")}
SCOPE_ORDER = {"product": 0, "brand": 1, "category": 2, "supplier": 3, "global": 4}

@dataclass(frozen=True)
class OfferCandidate:
    offer_id: int
    supplier_id: int
    supplier_code: str
    currency: str
    procurement_price: Decimal
    stock_quantity: Optional[Decimal] = None
    stock_fresh: bool = False
    lead_time_days: Optional[Decimal] = None
    reliability: Decimal = D("0.5")
    supplier_priority: int = 100
    must_keep_rrc: bool = False
    rrp: Optional[Decimal] = None
    rule: Optional[dict] = None
    qualitative_stock: bool = False


def _decimal(value, default=None):
    if value is None: return default
    return value if isinstance(value, Decimal) else D(str(value))


def calculate_score(candidates):
    """Score all eligible offers together. Missing stock/lead-time is omitted, not zero."""
    if not candidates: return []
    prices = [c.procurement_price for c in candidates]
    pmin, pmax = min(prices), max(prices)
    stocks = [c.stock_quantity for c in candidates if c.stock_fresh and c.stock_quantity is not None]
    smax = max(stocks) if stocks else None
    scored = []
    for c in candidates:
        parts = {"price": D(1) if pmax == pmin else (pmax-c.procurement_price)/(pmax-pmin)}
        if c.stock_fresh and c.stock_quantity is not None:
            parts["stock"] = D(1) if not smax else min(D(1), c.stock_quantity/smax)
        if c.lead_time_days is not None and c.lead_time_days >= 0:
            # Normalize delivery by the slowest known lead time; zero days is best.
            max_days = max((x.lead_time_days for x in candidates if x.lead_time_days is not None), default=D(0))
            parts["delivery"] = D(1) if max_days == 0 else (max_days-c.lead_time_days)/max_days
        parts["reliability"] = max(D(0), min(D(1), c.reliability))
        weight_sum = sum(WEIGHTS[k] for k in parts)
        score = sum(WEIGHTS[k]*v for k,v in parts.items())/weight_sum
        scored.append((score, parts, c))
    return sorted(scored, key=lambda x: (x[0],
        -(x[2].lead_time_days if x[2].lead_time_days is not None else D("999999")),
        x[2].stock_quantity if x[2].stock_fresh and x[2].stock_quantity is not None else D("-1"),
        -x[2].supplier_priority, -x[2].procurement_price, -x[2].offer_id), reverse=True)


def select_rule(rules):
    """Rules are already filtered to applicable scope keys; specificity beats priority."""
    if not rules: return None
    return sorted(rules, key=lambda r: (SCOPE_ORDER[r["scope_type"]], int(r.get("priority",100)), -int(r.get("id",0))))[0]


def calculate_retail_price(cost, rule, *, must_keep_rrc=False, rrp=None):
    """Return a legal cent/step price on the existing comparable cost basis.

    Exact rational intermediates prevent a rounded margin floor from admitting
    a price just below the true bound. No change to tax or offer selection.
    """
    from fractions import Fraction
    from math import lcm
    from decimal import InvalidOperation

    def number(value, name, default=None):
        try:
            value = _decimal(value, default)
            if value is None or not value.is_finite():
                raise ValueError(f"Некорректное значение: {name}")
            # Inputs are bounded beyond the existing NUMERIC column domains.
            if len(value.as_tuple().digits) > 80 or abs(value.as_tuple().exponent) > 80:
                raise ValueError(f"Недопустимая точность: {name}")
            return Fraction(value)
        except (InvalidOperation, TypeError, OverflowError) as exc:
            raise ValueError(f"Некорректное значение: {name}") from exc

    rule = rule or {}
    c = number(cost, "закупочная цена")
    if c <= 0:
        raise ValueError("Закупочная цена должна быть положительной")
    markup = number(rule.get("markup_percent"), "наценка", D(0))
    fixed = number(rule.get("fixed_markup"), "фиксированная наценка", D(0))
    margin = number(rule.get("min_margin_percent"), "маржа", D(0))
    if not 0 <= margin < 100:
        raise ValueError("Минимальная маржа должна быть от 0 до 100 (не включая 100)")
    lower = c / (1 - margin / 100)
    if rule.get("min_price") is not None:
        lower = max(lower, number(rule["min_price"], "минимальная цена"))
    # NUMERIC(20,6) has 14 integer digits; public connector emits cents.
    upper = Fraction(D("99999999999999.99"))
    if rule.get("max_price") is not None:
        upper = min(upper, number(rule["max_price"], "максимальная цена"))
    if must_keep_rrc:
        r = number(rrp, "РРЦ")
        if r <= 0:
            raise ValueError("Для must_keep_rrc отсутствует корректная рекомендованная цена")
        lower = max(lower, r)
    step = number(rule.get("rounding_step"), "шаг округления", D(1))
    if step <= 0:
        raise ValueError("Шаг округления должен быть положительным")
    mode = rule.get("rounding_mode", "ceil")
    if mode not in ("ceil", "nearest", "floor"):
        raise ValueError("Неизвестный режим округления")
    if lower > upper:
        raise ValueError("Несовместимые коммерческие ограничения")
    # Intersection of the step lattice and cent lattice, anchored at zero.
    denominator = lcm(step.denominator, 100)
    grid = Fraction(lcm(int(step * denominator), denominator // 100), denominator)
    lo = -(-lower // grid)
    hi = upper // grid
    if lo > hi:
        raise ValueError("Нет допустимой цены с заданным шагом и точностью")
    target = min(upper, max(lower, c * (1 + markup / 100) + fixed)) / grid
    if mode == "ceil":
        n = -(-target // 1)
    elif mode == "floor":
        n = target // 1
    else:
        n = (target + Fraction(1, 2)) // 1
    result = min(hi, max(lo, n)) * grid
    cents = result * 100
    if not (lower <= result <= upper and result > 0 and cents.denominator == 1 and (result / step).denominator == 1 and result * (1 - margin / 100) >= c):
        raise ValueError("Итоговая цена нарушает коммерческие ограничения")
    retail = D(f"{cents.numerator // 100}.{cents.numerator % 100:02d}")
    # The existing public connector serializes a float; fail closed if cents
    # cannot survive that representation. Do not change the API contract.
    if D(str(float(retail))) != retail:
        raise ValueError("Цена теряет точность при публичной сериализации")
    return retail


def _freshness_hours(supplier_code, policy, key, default):
    if supplier_code == "ocs": return D(str(default))
    try:
        value = D(str((policy or {}).get(key, default)))
        if value.is_finite() and value >= 0: return value
    except Exception:
        pass
    return D(str(default))


def _observed_fresh(observed, now, ttl, last_seen=None):
    if observed is None or observed > now or (last_seen is not None and observed < last_seen):
        return False
    age = now - observed
    seconds = D(age.days * 86400 + age.seconds) + D(age.microseconds) / D(1000000)
    return seconds <= ttl * D(3600)


# Shared with Publisher. Qualitative stock never contributes a numerical amount.
AVAILABLE_STOCK_SQL = """
    SELECT SUM(stock.quantity) AS quantity, BOOL_OR(stock.quantity_is_lower_bound) AS quantity_is_lower_bound,
           MIN(stock.observed_at) AS observed_at, MAX(stock.observed_at) AS latest_at,
           BOOL_OR(stock.quantity IS NULL) AS qualitative
    FROM supplier_offer_stocks stock
    WHERE stock.offer_id=o.id AND stock.observed_at>=o.last_seen_at
      AND stock.can_reserve IS DISTINCT FROM FALSE
      AND (stock.quantity>0 OR (stock.quantity IS NULL AND
          (sp.source_payload->'availability_v1'->o.shipment_city->stock.location_id->>'status')='available'
          AND (sp.source_payload->'availability_v1'->o.shipment_city->stock.location_id->>'quantity_kind')='qualitative'))
"""


def _load_candidates(conn, master_id, now):
    # The current table is unique by (offer_id, price_type), NOT by currency.
    # Filter time/currency before precedence. At most 2 procurement x 2 RRP rows per offer.
    rows = conn.execute("""
      SELECT o.id offer_id, s.id supplier_id, s.code supplier_code, s.adapter_code, s.reliability_score,
        s.priority supplier_priority, s.freshness_policy, sc.id category_id,
        mp.normalized_brand, o.must_keep_rrc, o.lead_time_days, o.available_for_order, o.last_seen_at,
        p.id price_id, p.amount procurement_price, p.currency, p.price_type procurement_price_type, p.observed_at price_observed_at,
        r.id rrp_id, r.price_type rrp_type, r.amount rrp, r.observed_at rrp_observed_at,
        st.quantity stock_quantity, st.quantity_is_lower_bound, st.observed_at stock_observed_at,
        st.latest_at stock_latest_at, st.qualitative stock_qualitative,
        sp.id supplier_product_id, sp.vat_percent
      FROM supplier_products sp
      JOIN suppliers s ON s.id=sp.supplier_id AND s.is_active=TRUE
      JOIN supplier_offers o ON o.supplier_product_id=sp.id
      JOIN supplier_offer_prices p ON p.offer_id=o.id AND p.price_type IN ('order','price_list')
        AND p.amount>0 AND p.currency IS NOT NULL
      JOIN product_match_decisions md ON md.supplier_product_id=sp.id AND md.status IN ('new_master','auto_matched','manual')
      JOIN master_products mp ON mp.id=sp.master_product_id
      LEFT JOIN supplier_categories sc ON sc.supplier_id=s.id AND sc.external_id=sp.category_external_id
      LEFT JOIN supplier_offer_prices r ON r.offer_id=o.id AND r.price_type IN ('end_user','end_user_web')
        AND r.currency=p.currency AND r.amount>0
      LEFT JOIN LATERAL (""" + AVAILABLE_STOCK_SQL + """) st ON TRUE
      WHERE mp.id=%s AND sp.is_active=TRUE AND o.available_for_order IS DISTINCT FROM FALSE
        AND (o.min_order_quantity IS NULL OR o.min_order_quantity<=1)
        AND (o.multiplicity IS NULL OR o.multiplicity<=1)
      ORDER BY o.id,p.id,r.id
    """, (master_id,)).fetchall()
    best = {}
    for raw in rows:
        row = dict(raw)
        policy = row["freshness_policy"] or {}
        ttl = _freshness_hours(row["supplier_code"], policy, "price_ttl_hours", 18)
        # A newer import of the offer which did not update a price cannot refresh it.
        last_seen = row.get("last_seen_at")
        if not _observed_fresh(row["price_observed_at"], now, ttl, last_seen):
            continue
        cost = D(row["procurement_price"])
        if not cost.is_finite() or cost <= 0:
            continue
        currency = row["currency"].strip().upper()
        rrp = _decimal(row["rrp"])
        if rrp is None or not rrp.is_finite() or rrp <= 0 or not _observed_fresh(row["rrp_observed_at"], now, ttl, last_seen):
            row.update(rrp=None, rrp_observed_at=None, rrp_id=None, rrp_type=None)
        # Stable tie-break within a given type; never compare nominal currencies.
        rank = (row["procurement_price_type"] == "order", row["price_observed_at"], row.get("price_id") or 0,
                row["rrp"] is not None, row.get("rrp_type") == "end_user",
                row["rrp_observed_at"] or datetime.min.replace(tzinfo=timezone.utc), row.get("rrp_id") or 0)
        key = (row["offer_id"], currency)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, row)
    candidates=[]; metadata=[]
    for (_,currency), (_,row) in sorted(best.items()):
        stock_ttl = _freshness_hours(row["supplier_code"], row["freshness_policy"], "stock_ttl_hours", 12)
        stock_fresh = _observed_fresh(row["stock_observed_at"], now, stock_ttl)
        if row.get("stock_latest_at") is not None and row["stock_latest_at"] > now:
            stock_fresh = False
        quantity = _decimal(row["stock_quantity"])
        if quantity is not None and (not quantity.is_finite() or quantity < 0):
            stock_fresh = False
        qualitative = bool(stock_fresh and row.get("stock_qualitative"))
        if row["available_for_order"] is None and not (qualitative or stock_fresh and quantity is not None and quantity > 0):
            continue
        c = OfferCandidate(row["offer_id"],row["supplier_id"],row["supplier_code"],currency,
            D(row["procurement_price"]), quantity if stock_fresh else None,
            stock_fresh, D(row["lead_time_days"]) if row["lead_time_days"] is not None else None,
            D(row["reliability_score"]),row["supplier_priority"],bool(row["must_keep_rrc"]),D(row["rrp"]) if row["rrp"] is not None else None,
            qualitative_stock=qualitative)
        candidates.append(c); metadata.append((row,c))
    return candidates, metadata


def _rule_for(conn, master_id, row, currency, now):
    keys = [("product",str(master_id)),("brand",row["normalized_brand"]),
            ("category",str(row["category_id"]) if row["category_id"] is not None else None),
            ("supplier",str(row["supplier_id"])),("global","*")]
    rules=[]
    for scope,key in keys:
        if key is None: continue
        found=conn.execute("""SELECT * FROM pricing_rules WHERE scope_type=%s AND scope_key=%s AND is_active=TRUE
          AND (currency IS NULL OR currency=%s) AND (valid_from IS NULL OR valid_from<=%s)
          AND (valid_until IS NULL OR valid_until>%s) ORDER BY priority,id DESC LIMIT 1""",
          (scope,key,currency,now,now)).fetchone()
        if found: rules.append(dict(found))
    return select_rule(rules)


def _native_rub(row, candidate):
    # Only the existing OCS adapter demonstrably preserves source currency.
    # file_price converts to RUB and loses rate provenance; never infer from RUB alone.
    return row.get("adapter_code") == "ocs" and candidate.currency == "RUB"


def _commercial_choice(conn, master_id, meta, currency, now):
    group = [(r,c) for r,c in meta if c.currency == currency]
    if not group: return None
    # Prefer the same positive, fresh reservable stock population as Publisher.
    stocked = [(r,c) for r,c in group if c.stock_fresh and c.stock_quantity is not None and c.stock_quantity > 0]
    if stocked: group = stocked
    rows = {c.offer_id:r for r,c in group}
    allow_next = all(_native_rub(r,c) for r,c in group)
    first = None
    for score,parts,c in calculate_score([c for _,c in group]):
        row = rows[c.offer_id]
        rule = _rule_for(conn,master_id,row,currency,now)
        retail = None; reason = None
        try:
            if rule is None: raise ValueError("Не найдено активное правило ценообразования для товара")
            retail = calculate_retail_price(c.procurement_price,rule,must_keep_rrc=c.must_keep_rrc,rrp=c.rrp)
        except ValueError as exc:
            reason = str(exc)
        result = dict(score=score,parts=parts,candidate=c,row=row,rule=rule,retail=retail,reason=reason)
        if first is None: first = result
        if retail is not None or not allow_next: return result
    return first


def _commercial_snapshot(row, candidate, rule):
    """Versioned internal proof. No secrets, no tax recalculation, no new DDL."""
    def value(x):
        if isinstance(x, datetime): return x.astimezone(timezone.utc).isoformat()
        if isinstance(x, Decimal): return str(x)
        return x
    keys = ('id','scope_type','scope_key','currency','markup_percent','fixed_markup','min_margin_percent',
            'rounding_mode','rounding_step','min_price','max_price','priority','is_active','valid_from','valid_until','updated_at')
    fields = ('price_id','procurement_price_type','price_observed_at','last_seen_at','rrp_id','rrp_type','rrp_observed_at',
              'vat_percent','adapter_code','supplier_product_id','normalized_brand','category_id','available_for_order')
    return {'version':1,'offer_id':candidate.offer_id,'supplier_id':candidate.supplier_id,
            'currency':candidate.currency,'cost':str(candidate.procurement_price),'rrp':value(candidate.rrp),
            'must_keep_rrc':candidate.must_keep_rrc,'inputs':{k:value(row.get(k)) for k in fields},
            'rule':{k:value(rule.get(k)) for k in keys}}


def run_pricing(*, master_product_ids=None, currency=None):
    """Calculate current price for linked products. Procurement data stays internal."""
    from db import connect, jsonb
    now=datetime.now(timezone.utc)
    summary={"calculated":0,"needs_update":0,"skipped":0}
    with connect() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        params=[]; where=""
        if master_product_ids is not None:
            where=" WHERE id = ANY(%s)"; params.append(list(master_product_ids))
        products=conn.execute("SELECT id FROM master_products"+where+" ORDER BY id",params).fetchall()
        for product in products:
            mid=product["id"]
            candidates, meta = _load_candidates(conn,mid,now)
            if currency:
                candidates=[c for c in candidates if c.currency==currency.upper()]
                meta=[m for m in meta if m[1].currency==currency.upper()]
            # Never compare procurement amounts across currencies.
            currencies=sorted({c.currency for c in candidates})
            for cur in currencies:
                decision = _commercial_choice(conn,mid,meta,cur,now)
                chosen_score,parts,chosen,row,rule,retail = (decision[k] for k in ('score','parts','candidate','row','rule','retail'))
                if retail is not None:
                    status="calculated"; explanation={"rule_id":rule["id"],
                      "rule_scope":rule["scope_type"],"procurement_price_type":row["procurement_price_type"],
                      "must_keep_rrc":chosen.must_keep_rrc,"rrp_floor":str(chosen.rrp) if chosen.rrp is not None else None,
                      "rounding_mode":rule.get("rounding_mode","ceil"),"rounding_step":str(rule.get("rounding_step",1)),
                      "selection":"first commercially valid offer in eligible ranking",
                      "score_components":{k:str(v) for k,v in parts.items()}}
                    if _native_rub(row,chosen):
                        explanation["commercial_snapshot_v1"] = _commercial_snapshot(row,chosen,rule)
                else:
                    status="needs_update"; explanation={"reason":decision["reason"],"must_keep_rrc":chosen.must_keep_rrc}
                calc=conn.execute("""INSERT INTO pricing_calculations(master_product_id,currency,status,selected_offer_id,
                  selected_supplier_id,procurement_price,retail_price,rule_id,score,score_breakdown,explanation)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                  (mid,cur,status,chosen.offer_id,chosen.supplier_id,chosen.procurement_price,retail,
                   rule["id"] if rule else None,chosen_score,jsonb({k:str(v) for k,v in parts.items()}),jsonb(explanation))).fetchone()
                if status=="calculated":
                    conn.execute("""INSERT INTO master_product_prices(master_product_id,currency,retail_price,status,
                      selected_offer_id,selected_supplier_id,calculation_id,calculated_at)
                      VALUES (%s,%s,%s,'active',%s,%s,%s,now()) ON CONFLICT(master_product_id,currency) DO UPDATE SET
                      retail_price=EXCLUDED.retail_price,status='active',selected_offer_id=EXCLUDED.selected_offer_id,
                      selected_supplier_id=EXCLUDED.selected_supplier_id,calculation_id=EXCLUDED.calculation_id,calculated_at=now()""",
                      (mid,cur,retail,chosen.offer_id,chosen.supplier_id,calc["id"]))
                    conn.execute("INSERT INTO master_product_price_history(master_product_id,currency,retail_price,status,calculation_id) VALUES (%s,%s,%s,'active',%s)", (mid,cur,retail,calc["id"]))
                    summary["calculated"]+=1
                else:
                    conn.execute("UPDATE master_product_prices SET status='needs_update',calculated_at=now() WHERE master_product_id=%s AND currency=%s",(mid,cur))
                    summary["needs_update"]+=1
            # Any previously published currency without a fresh eligible offer is stale.
            existing=conn.execute("SELECT currency FROM master_product_prices WHERE master_product_id=%s",(mid,)).fetchall()
            for item in existing:
                existing_currency=item["currency"].strip()
                if (not currency or existing_currency == currency.upper()) and existing_currency not in currencies:
                    conn.execute("UPDATE master_product_prices SET status='needs_update',calculated_at=now() WHERE master_product_id=%s AND currency=%s",(mid,existing_currency))
                    conn.execute("INSERT INTO pricing_calculations(master_product_id,currency,status,explanation) VALUES (%s,%s,'needs_update',%s)",
                      (mid,existing_currency,jsonb({"reason":"no_fresh_valid_supplier_offer_for_currency","previous_retail_price_preserved":True})))
                    summary["needs_update"]+=1
            if not currencies: summary["skipped"]+=1
    return summary
