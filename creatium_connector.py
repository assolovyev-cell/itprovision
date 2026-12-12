"""Read-only Creatium API-table connector and storefront publication selector."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from public_properties import project_properties, render_specs

from pricing import (_freshness_hours, _observed_fresh, _load_candidates, financial_snapshot, AVAILABLE_STOCK_SQL, _native_rub)
from finance_pricing import financial_decision, reference_fx

DATASETS = {"products", "categories", "product_properties"}
try:
    MAX_PAGE_SIZE = max(1, int(os.environ.get("CREATIUM_MAX_ROWS", "5000")))
except (TypeError, ValueError):
    MAX_PAGE_SIZE = 5000

PRODUCT_COLUMNS = [
    {"id": "sku", "name": "SKU", "type": "string"},
    {"id": "master_product_id", "name": "ID товара", "type": "string"},
    {"id": "title", "name": "Название", "type": "string"},
    {"id": "brand", "name": "Бренд", "type": "string"},
    {"id": "mpn", "name": "Артикул производителя", "type": "string"},
    {"id": "price", "name": "Цена", "type": "number"},
    {"id": "price_status", "name": "Статус цены", "type": "string"},
    {"id": "price_label", "name": "Отображение цены", "type": "string"},
    {"id": "currency", "name": "Валюта", "type": "string"},
    {"id": "qty", "name": "Доступный остаток", "type": "number"},
    {"id": "in_stock", "name": "Наличие", "type": "string"},
    {"id": "category_ids", "name": "Категории", "type": "string"},
    {"id": "image", "name": "Изображение", "type": "image"},
    {"id": "specs", "name": "Характеристики", "type": "markdown"},
    {"id": "created_at", "name": "Дата создания", "type": "string"},
    {"id": "updated_at", "name": "Дата изменения", "type": "string"},
]
CATEGORY_COLUMNS = [
    {"id": "id", "name": "ID", "type": "string"},
    {"id": "name", "name": "Название", "type": "string"},
    {"id": "parent_id", "name": "Родительская категория", "type": "string"},
    {"id": "code", "name": "Код", "type": "string"},
    {"id": "sort_order", "name": "Порядок", "type": "number"},
    {"id": "publish_enabled", "name": "Разрешена публикация", "type": "string"},
]
PROPERTY_COLUMNS = [
    {"id": "product_sku", "name": "SKU товара", "type": "string"},
    {"id": "name", "name": "Характеристика", "type": "string"},
    {"id": "value", "name": "Значение", "type": "string"},
]


def _json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _image_payload(url):
    from security_policy import media_url
    approved = media_url(url)
    return {"file": approved} if approved else None


def _fresh(row, now):
    policy = row.get("freshness_policy") or {}
    ttl = _freshness_hours(row.get("supplier_code"), policy, "stock_ttl_hours", 12)
    observed = row.get("stock_observed_at")
    latest = row.get("stock_latest_at")
    return _observed_fresh(observed, now, ttl) and (latest is None or latest <= now)


def _eligible_offers_bulk(conn, master_ids: list[int], now: datetime):
    # Enable only after verifying NULL quantity with the connected storefront.
    qualitative_enabled = os.getenv("ITPROVISION_PUBLISH_QUALITATIVE_STOCK") == "1"
    if not master_ids:
        return {}
    rows = conn.execute("""
      SELECT sp.master_product_id, o.id AS offer_id, s.id AS supplier_id, s.code AS supplier_code, s.adapter_code,
        s.priority AS supplier_priority, s.reliability_score, s.freshness_policy,
        o.available_for_order, o.min_order_quantity, o.multiplicity, o.lead_time_days,
        st.quantity AS stock_quantity, st.observed_at AS stock_observed_at,
        st.qualitative AS stock_qualitative, st.latest_at AS stock_latest_at,
        sp.id AS supplier_product_id
      FROM supplier_products sp
      JOIN suppliers s ON s.id=sp.supplier_id AND s.is_active=TRUE AND s.reliability_score>0
      JOIN supplier_offers o ON o.supplier_product_id=sp.id
      JOIN product_match_decisions md ON md.supplier_product_id=sp.id
        AND md.status IN ('new_master','auto_matched','manual')
      LEFT JOIN LATERAL (""" + AVAILABLE_STOCK_SQL + """) st ON TRUE
      WHERE sp.master_product_id=ANY(%s) AND sp.is_active=TRUE
        AND o.available_for_order IS DISTINCT FROM FALSE
        AND (o.min_order_quantity IS NULL OR o.min_order_quantity<=1)
        AND (o.multiplicity IS NULL OR o.multiplicity<=1)
      ORDER BY s.priority, s.id, o.id
    """, (master_ids,)).fetchall()
    eligible = {}
    for row in rows:
        row = dict(row)
        if (row.get("available_for_order") is False or
                row.get("reliability_score") is not None and Decimal(str(row["reliability_score"])) <= 0):
            continue
        quantity = Decimal(str(row["stock_quantity"])) if row.get("stock_quantity") is not None else Decimal(0)
        if not quantity.is_finite() or quantity <= 0:
            if not (qualitative_enabled and row.get("stock_qualitative") and quantity == 0):
                continue
            row["stock_quantity"] = None
        if not _fresh(row, now):
            continue
        if row.get("can_reserve_ok") is False:
            continue
        eligible.setdefault(int(row["master_product_id"]), []).append(row)
    return eligible


def _eligible_offers(conn, master_id: int, now: datetime):
    return _eligible_offers_bulk(conn, [int(master_id)], now).get(int(master_id), [])


def _public_quantity(row):
    quantity = row["stock_quantity"]
    return None if quantity is None else float(quantity)


def _request_offer(rows):
    row = min(rows, key=lambda r: (
        int(r["supplier_priority"] if r.get("supplier_priority") is not None else 100),
        -Decimal(str(r["reliability_score"] if r.get("reliability_score") is not None else 0.5)),
        Decimal(str(r.get("lead_time_days") if r.get("lead_time_days") is not None else 999999)),
        -Decimal(str(r.get("stock_quantity") or 0)), int(r["offer_id"])))
    return {**row, "retail_price": None, "price_status": "request"}


# Only a calculation linked to the active row and matching the current inputs is public.
# Aliases kept internal; not part of any Creatium dataset.
_RETAIL_SQL = """SELECT pp.master_product_id,pp.selected_offer_id,pp.retail_price,
        pc.retail_price AS calculation_retail_price,pc.procurement_price,pc.rule_id,pc.explanation,pp.calculation_id
        FROM master_product_prices pp JOIN pricing_calculations pc ON pc.id=pp.calculation_id
          AND pc.master_product_id=pp.master_product_id AND pc.currency=pp.currency
          AND pc.selected_offer_id=pp.selected_offer_id AND pc.selected_supplier_id=pp.selected_supplier_id
          AND pc.status='calculated'
        WHERE pp.status='active' AND pp.selected_offer_id IS NOT NULL"""


def _fx_schema_present(conn):
    row = conn.execute("SELECT pg_catalog.to_regnamespace('fx') IS NOT NULL AS present").fetchone()
    return row is None or row["present"] is not False


def _select_offer(conn, master_id: int, rows: list[dict], currency: str, now: datetime, retail_prices=None, *, fx_schema_present=None):
    if not rows: return None
    fallback = _request_offer(rows)
    if currency.upper() != "RUB":
        return fallback
    # Схема кандидата не содержит доверенного контракта допуска. Отсутствие
    # состояния PRODUCT и других областей не доказывает, что они разрешают цену.
    if fx_schema_present is None:
        fx_schema_present = _fx_schema_present(conn)
    if fx_schema_present:
        from fx_scope_proof import read_activated_price

        return read_activated_price(conn,master_id,rows,now,retail_prices) or fallback
    _, meta = _load_candidates(conn, master_id, now)
    eligible = {r["offer_id"]:r for r in rows}
    current = [(row, candidate) for row, candidate in meta if candidate.offer_id in eligible]
    domestic = [(row, candidate) for row, candidate in current
                if candidate.currency == "RUB" and candidate.stock_fresh]
    foreign = [candidate for _, candidate in current if candidate.currency != "RUB"]
    if {c.offer_id for _, c in domestic} | {c.offer_id for c in foreign} != set(eligible):
        return fallback
    if foreign:
        foreign_suppliers = {c.supplier_id for _, c in meta if c.currency != "RUB"}
        if not domestic or any(
            c.supplier_id in foreign_suppliers or not _native_rub(row, c)
            or row.get("import_evidence") or row.get("legacy_price_evidence")
            for row, c in domestic
        ):
            return fallback
        if any(reference_fx(conn, code, now) is not None for code in {c.currency for c in foreign}):
            return fallback
    group = domestic
    decision, _ = financial_decision(conn, master_id, group, now, all_required=True)
    if not decision: return fallback
    chosen = decision["candidate"]
    selected = {**eligible[chosen.offer_id], "procurement_price":chosen.procurement_price,
                "currency":chosen.currency, "price_observed_at":decision["row"]["price_observed_at"],
                "retail_price":None,"price_status":"request"}
    if decision["retail"] is None: return selected
    if retail_prices is not None:
        record = retail_prices.get(chosen.offer_id)
    else:
        record = conn.execute(_RETAIL_SQL + " AND pp.master_product_id=%s AND pp.currency=%s AND pp.selected_offer_id=%s",
                              (master_id,currency.upper(),chosen.offer_id)).fetchone()
    # Bare retail numbers and calculations predating the snapshot are not proof.
    if not isinstance(record,dict): return selected
    explanation=record.get("explanation") or {}
    if (isinstance(explanation,dict)
        and explanation.get("financial_snapshot_v2") == financial_snapshot(decision)
        and record.get("rule_id") == decision["rule"]["id"]
        and record.get("procurement_price") == chosen.procurement_price
        and record.get("retail_price") == decision["retail"] == record.get("calculation_retail_price")):
        selected.update(retail_price=decision["retail"],price_status="active")
    return selected


def _product_rows(conn, *, include_properties=False):
    settings = conn.execute("SELECT enabled,currency FROM publisher_settings WHERE id=1").fetchone()
    if not settings or not settings["enabled"]:
        return []
    currency = (settings["currency"] or "RUB").strip().upper()
    products = conn.execute("""
      WITH product_category_map AS (
        SELECT master_product_id,category_id FROM master_product_categories
        UNION
        SELECT sp.master_product_id,scm.master_category_id
        FROM supplier_products sp JOIN supplier_category_mappings scm
          ON scm.supplier_id=sp.supplier_id AND scm.supplier_category_external_id=sp.category_external_id
          AND scm.is_active=TRUE
        WHERE sp.master_product_id IS NOT NULL AND sp.is_active=TRUE
      )
      SELECT mp.id, mp.mpn, mp.brand, mp.canonical_name, mp.created_at, mp.updated_at,
        COALESCE(array_agg(DISTINCT mc.id) FILTER (WHERE mc.id IS NOT NULL), ARRAY[]::bigint[]) AS category_ids,
        COALESCE(array_agg(DISTINCT mc.name) FILTER (WHERE mc.name IS NOT NULL), ARRAY[]::text[]) AS category_names,
        COALESCE((SELECT image_urls->>0 FROM supplier_product_content c
          JOIN supplier_products sp2 ON sp2.id=c.supplier_product_id
          WHERE sp2.master_product_id=mp.id AND jsonb_typeof(c.image_urls)='array'
            AND jsonb_array_length(c.image_urls)>0 ORDER BY c.updated_at DESC LIMIT 1),'') AS image
      FROM master_products mp
      JOIN product_category_map pcm ON pcm.master_product_id=mp.id
      JOIN master_categories mc ON mc.id=pcm.category_id AND mc.is_active=TRUE AND mc.publish_enabled=TRUE
      GROUP BY mp.id
      ORDER BY mp.id
    """).fetchall()
    now = datetime.now(timezone.utc)
    product_ids=[int(p["id"]) for p in products]
    offers_by_product=_eligible_offers_bulk(conn,product_ids,now)
    retail_rows=conn.execute(_RETAIL_SQL + " AND pp.master_product_id=ANY(%s) AND pp.currency=%s",
        (product_ids,currency)).fetchall() if product_ids else []
    retail_by_product={}
    for rr in retail_rows:
        retail_by_product.setdefault(int(rr["master_product_id"]),{})[int(rr["selected_offer_id"])]=dict(rr)
    content_rows=conn.execute("""SELECT DISTINCT ON (sp.master_product_id)
        sp.master_product_id,c.properties FROM supplier_product_content c
        JOIN supplier_products sp ON sp.id=c.supplier_product_id
        WHERE sp.master_product_id=ANY(%s) ORDER BY sp.master_product_id,c.updated_at DESC,c.id DESC""",
        (product_ids,)).fetchall() if product_ids else []
    content_by_product={int(r["master_product_id"]):r["properties"] for r in content_rows}
    output = []
    fx_schema_present = _fx_schema_present(conn) if offers_by_product else None
    for product in products:
        product = dict(product)
        offers = offers_by_product.get(int(product["id"]),[])
        chosen = _select_offer(conn, product["id"], offers, currency, now,
                               retail_prices=retail_by_product.get(int(product["id"]),{}),
                               fx_schema_present=fx_schema_present)
        if not chosen:
            continue
        properties=content_by_product.get(int(product["id"]),[])
        public_pairs = project_properties(properties)
        sku = f"ITP-{product['id']}"
        title = product.get("canonical_name") or product.get("mpn") or sku
        output.append({
            "sku": sku, "master_product_id": str(product["id"]), "title": str(title),
            "brand": product.get("brand") or "", "mpn": product.get("mpn") or "",
            "price": float(chosen["retail_price"]) if chosen["retail_price"] is not None else None,
            "price_status": chosen["price_status"],
            "price_label": {"active":"Цена рассчитана", "request":"Цена по запросу", "pending":"Цена уточняется"}[chosen["price_status"]],
            "currency": currency, "qty": _public_quantity(chosen),
            "in_stock": "В наличии", "category_ids": ",".join(str(x) for x in product["category_ids"]),
            "image": _image_payload(product.get("image")), "specs": render_specs(public_pairs),
            "created_at": _json_value(product["created_at"]),
            "updated_at": _json_value(product["updated_at"]),
        })
        if include_properties:
            output[-1]["_public_properties"] = public_pairs
    return output


def product_eligibility(conn, master_id: int):
    product=conn.execute("SELECT id FROM master_products WHERE id=%s",(int(master_id),)).fetchone()
    if not product:
        raise KeyError(master_id)
    categories=conn.execute("""WITH product_category_map AS (
        SELECT category_id,'manual'::text AS source FROM master_product_categories WHERE master_product_id=%s
        UNION
        SELECT scm.master_category_id,'supplier_mapping'::text AS source
        FROM supplier_products sp JOIN supplier_category_mappings scm
          ON scm.supplier_id=sp.supplier_id AND scm.supplier_category_external_id=sp.category_external_id
          AND scm.is_active=TRUE
        WHERE sp.master_product_id=%s AND sp.is_active=TRUE
      )
      SELECT mc.id,mc.name,mc.publish_enabled,mc.is_active,pcm.source
      FROM product_category_map pcm JOIN master_categories mc ON mc.id=pcm.category_id
      ORDER BY mc.id""",(int(master_id),int(master_id))).fetchall()
    allowed=[dict(c) for c in categories if c["is_active"] and c["publish_enabled"]]
    now=datetime.now(timezone.utc)
    offers=_eligible_offers(conn,int(master_id),now)
    reasons=[]
    if not offers: reasons.append("no_available_orderable_offer_with_fresh_positive_stock")
    if not allowed: reasons.append("no_assigned_publication_enabled_category")
    settings=conn.execute("SELECT enabled,currency FROM publisher_settings WHERE id=1").fetchone()
    if not settings or not settings["enabled"]: reasons.append("publisher_disabled")
    can_evaluate_price=bool(offers and allowed and settings and settings["enabled"])
    chosen=_select_offer(conn,int(master_id),offers,(settings["currency"] if settings else "RUB").strip(),now) if can_evaluate_price else None
    if chosen and chosen["price_status"]=="request": price_status="request"
    elif chosen and chosen["price_status"]=="pending": price_status="pending"
    elif chosen: price_status="active"
    else: price_status=None
    eligible=bool(offers and allowed and settings and settings["enabled"] and chosen)
    return {"master_product_id":int(master_id),"eligible":eligible,
        "reason_codes":reasons,"assigned_categories":[{"id":c["id"],"name":c["name"],"publish_enabled":c["publish_enabled"],"source":c["source"]} for c in categories],
        "selected_offer_id":chosen["offer_id"] if chosen else None,
        "selected_supplier_id":chosen["supplier_id"] if chosen else None,
        "available_stock":_public_quantity(chosen) if chosen else None,
        "price_status":price_status}


def _category_rows(conn):
    settings = conn.execute("SELECT enabled FROM publisher_settings WHERE id=1").fetchone()
    if not settings or not settings["enabled"]:
        return []
    rows = conn.execute("""WITH RECURSIVE visible_categories AS (
          SELECT id,parent_id FROM master_categories WHERE is_active=TRUE AND publish_enabled=TRUE
          UNION
          SELECT parent.id,parent.parent_id FROM master_categories parent
            JOIN visible_categories child ON child.parent_id=parent.id
        )
        SELECT c.id,c.name,c.parent_id,c.code,c.sort_order,c.publish_enabled
        FROM master_categories c JOIN visible_categories v ON v.id=c.id
        ORDER BY c.sort_order,c.name,c.id""").fetchall()
    result=[]
    for row in rows:
        item={k:_json_value(v) for k,v in dict(row).items()}
        item["id"]=str(item["id"])
        item["parent_id"]=str(item["parent_id"]) if item["parent_id"] is not None else ""
        item["publish_enabled"]="true" if item["publish_enabled"] else "false"
        result.append(item)
    return result


def _property_rows(conn, products):
    published_ids = {int(row["master_product_id"]) for row in products}
    if not published_ids:
        return []
    # Reuse the exact projection already selected by _product_rows in the
    # public dataset request; fallback supports direct internal callers.
    if all("_public_properties" in row for row in products):
        return [{"product_sku": row["sku"], "name": name, "value": value}
                for row in products for name, value in row["_public_properties"]]
    rows = conn.execute("""SELECT DISTINCT ON (sp.master_product_id)
        sp.master_product_id AS id, c.id AS content_id, c.updated_at, c.properties
        FROM supplier_product_content c JOIN supplier_products sp ON sp.id=c.supplier_product_id
        WHERE sp.master_product_id=ANY(%s)
        ORDER BY sp.master_product_id,c.updated_at DESC,c.id DESC""",
        (sorted(published_ids),)).fetchall()
    result=[]; seen=set()
    for row in rows:
        master_id=int(row["id"])
        if master_id not in published_ids or master_id in seen: continue
        seen.add(master_id)
        result.extend({"product_sku":f"ITP-{master_id}","name":name,"value":value}
                      for name,value in project_properties(row.get("properties")))
    return result


def _apply_properties(rows, properties, allowed):
    if properties is None: return rows
    if not isinstance(properties, dict):
        raise ValueError("properties должен быть объектом")
    if any(not isinstance(key,str) or not isinstance(value,str) for key,value in properties.items()):
        raise ValueError("ключи и значения properties должны быть строками")
    unknown=set(properties)-set(allowed)
    if unknown: raise ValueError(f"Неизвестные фильтры: {', '.join(sorted(unknown))}")
    result=rows
    for key,value in properties.items():
        result=[r for r in result if str(r.get(key, "")) == str(value)]
    return result


def _sort_rows(rows, sort, allowed):
    if sort is None: return rows
    if not isinstance(sort,list): raise ValueError("sort должен быть массивом")
    result=list(rows)
    for item in reversed(sort):
        if not isinstance(item,dict) or item.get("column") not in allowed:
            raise ValueError("Недопустимое поле сортировки")
        direction=str(item.get("direction","asc")).lower()
        if direction not in ("asc","desc"): raise ValueError("direction должен быть asc или desc")
        key=item["column"]
        numeric = key in {"price", "qty", "sort_order"}
        def sort_key(row):
            value=row.get(key)
            if value is None: return (1, 0 if numeric else "")
            if numeric:
                try: return (0, Decimal(str(value)))
                except Exception: return (1, Decimal(0))
            return (0, str(value).casefold())
        result.sort(key=sort_key, reverse=direction=="desc")
    return result


def build_response(conn, dataset: str, payload: dict):
    if dataset not in DATASETS: raise KeyError(dataset)
    if not isinstance(payload,dict): raise ValueError("Тело запроса должно быть JSON-объектом")
    raw_limit=payload.get("limit",100)
    raw_skip=payload.get("skip",0)
    if isinstance(raw_limit,bool) or not isinstance(raw_limit,int) or isinstance(raw_skip,bool) or not isinstance(raw_skip,int):
        raise ValueError("limit и skip должны быть целыми числами")
    limit=raw_limit
    skip=raw_skip
    if limit < 0 or skip < 0: raise ValueError("limit и skip не могут быть отрицательными")
    if dataset=="products":
        rows=_product_rows(conn); columns=PRODUCT_COLUMNS
        allowed={"sku","master_product_id","title","brand","mpn","price","price_status","price_label","currency","qty","in_stock","category_ids"}
    elif dataset=="categories":
        rows=_category_rows(conn); columns=CATEGORY_COLUMNS
        allowed={"id","name","parent_id","code","publish_enabled"}
    else:
        products=_product_rows(conn, include_properties=True)
        rows=_property_rows(conn,products); columns=PROPERTY_COLUMNS
        allowed={"product_sku","name","value"}
    rows=_apply_properties(rows,payload.get("properties"),allowed)
    sort_allowed={c["id"] for c in columns}
    rows=_sort_rows(rows,payload.get("sort"),sort_allowed)
    total=len(rows)
    if limit==0:
        if total>MAX_PAGE_SIZE:
            raise OverflowError(f"Выборка содержит {total} строк; максимальная выдача за запрос {MAX_PAGE_SIZE}")
        page=rows[skip:]
    else:
        if limit>MAX_PAGE_SIZE: raise OverflowError(f"limit превышает максимум {MAX_PAGE_SIZE}")
        page=rows[skip:skip+limit]
    return {"columns":columns,"rows":page,"totalCount":total}


def validate_signature(raw_body: bytes, token: str, signature: str) -> bool:
    import hashlib, hmac
    expected_token=os.environ.get("CREATIUM_CONNECTOR_TOKEN","")
    secret=os.environ.get("CREATIUM_CONNECTOR_HMAC_SECRET","")
    if not (expected_token and token and hmac.compare_digest(token.encode(),expected_token.encode())):
        return False
    # HMAC is an additional control when Creatium (or a trusted reverse proxy)
    # can generate a per-request signature. Static-token HTTPS mode remains
    # available because a table-import UI may only support fixed headers.
    if not secret:
        return True
    return bool(signature and hmac.compare_digest(signature.lower().encode(),
        hmac.new(secret.encode(),raw_body,hashlib.sha256).hexdigest().encode()))
