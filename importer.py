"""Общий транзакционный импорт для любого SupplierAdapter."""
from __future__ import annotations
from datetime import datetime, timezone
import re
from db import connect, jsonb


def _import_supplier(adapter, shipment_city: str, *, environment="test", config=None, sync_job_id=None, fx_batch=None, batch_connection=None):
    # Получаем и валидируем полный ответ ДО открытия транзакции записи.
    started_at = datetime.now(timezone.utc)
    categories = tuple(adapter.get_categories())
    category_ids = tuple(c.external_id for c in categories if not any(x.parent_external_id == c.external_id for x in categories))
    if not category_ids:
        raise ValueError(f"Поставщик {adapter.supplier_code}: нет конечных категорий")
    offers = tuple(adapter.get_offers(category_ids, shipment_city))
    source_evidence = getattr(adapter, "source_evidence", None)
    content = ({item.external_product_id: item for item in
                adapter.get_content(tuple(offer.external_product_id for offer in offers))}
               if source_evidence else {})
    full_snapshot = getattr(adapter, "full_snapshot", True)
    observed_at = getattr(adapter, "observed_at", None) or started_at
    if observed_at > started_at:
        raise ValueError("Время наблюдения позже начала импорта")
    seen = set()
    for offer in offers:
        if offer.supplier_code != adapter.supplier_code:
            raise ValueError("Код поставщика в предложении не совпадает с адаптером")
        if offer.product.supplier_code != adapter.supplier_code:
            raise ValueError("Код поставщика в товаре не совпадает с адаптером")
        if offer.external_product_id != offer.product.external_id:
            raise ValueError("external_product_id не совпадает с product.external_id")
        key = (offer.external_product_id, offer.shipment_city)
        if key in seen:
            raise ValueError(f"Повтор предложения {key}")
        seen.add(key)
        if offer.shipment_city != shipment_city:
            raise ValueError("Адаптер вернул предложение для другого города отгрузки")
        if len({p.price_type for p in offer.prices}) != len(offer.prices):
            raise ValueError("Повтор типа цены")
        if len({s.location_id or "" for s in offer.stock}) != len(offer.stock):
            raise ValueError("Повтор склада")
        for stock in offer.stock:
            if stock.quantity is not None and (not stock.quantity.is_finite() or stock.quantity < 0):
                raise ValueError("Некорректный остаток")
        for price in offer.prices:
            if price.amount is not None and (not price.amount.is_finite() or price.amount < 0):
                raise ValueError("Отрицательная цена")
            if price.currency is not None and not re.fullmatch(r"[A-Z]{3}", price.currency):
                raise ValueError("Некорректный код валюты")
            if price.amount is not None and not price.currency:
                raise ValueError("У цены отсутствует валюта")

    with (connect() if batch_connection is None else batch_connection) as conn:
        supplier = conn.execute("""
          INSERT INTO suppliers(code,name,adapter_code,environment,config)
          VALUES (%s,%s,%s,%s,%s)
          ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name, adapter_code=EXCLUDED.adapter_code,
            environment=EXCLUDED.environment,
            config=(EXCLUDED.config - 'availability_profile') ||
              CASE WHEN suppliers.config ? 'availability_profile'
                   THEN jsonb_build_object('availability_profile', suppliers.config->'availability_profile')
                   WHEN EXCLUDED.config ? 'availability_profile'
                   THEN jsonb_build_object('availability_profile', EXCLUDED.config->'availability_profile')
                   ELSE '{}'::jsonb END ||
              CASE WHEN suppliers.config ? 'import_profile'
                   THEN jsonb_build_object('import_profile', suppliers.config->'import_profile')
                   ELSE '{}'::jsonb END, updated_at=now()
          RETURNING id, config
        """, (adapter.supplier_code, getattr(adapter, "supplier_name", None) or ("OCS" if adapter.supplier_code == "ocs" else adapter.supplier_code.upper()),
              getattr(adapter, "adapter_code", None) or adapter.supplier_code,
              environment, jsonb(config or {}))).fetchone()
        sid = supplier["id"]
        if (getattr(adapter, "adapter_code", None) == "file_price"
                and supplier["config"].get("import_profile") != (config or {}).get("import_profile")):
            raise ValueError("Профиль импорта изменился после получения задания")
        source_digest = getattr(adapter, "source_sha256", None)
        first_snapshot = False
        if source_digest is not None:
            previous = conn.execute("""SELECT report->>'source_observed_at' AS observed_at
              FROM price_file_imports WHERE supplier_id=%s AND file_sha256=%s
                AND report->>'shipment_city'=%s AND report ? 'source_observed_at'
              ORDER BY id LIMIT 1""", (sid, source_digest, shipment_city)).fetchone()
            if previous:
                observed_at = datetime.fromisoformat(previous["observed_at"])
            else:
                first_snapshot = True
        if fx_batch is not None:
            from fx_import_batch import begin_batch, finish_batch, raw_price_text

            if not full_snapshot or not offers:
                raise ValueError("FX batch requires a complete nonempty snapshot")
            if begin_batch(conn, fx_batch, sid, shipment_city, observed_at):
                return {"supplier": adapter.supplier_code, "categories": len(categories),
                        "products": len(offers), "offers": len(offers)}
            provenance_rows = []
        # Supplier upsert holds the row lock until commit. Compare after acquiring it,
        # so an older fetch finishing late cannot replace a newer snapshot.
        latest = conn.execute("""SELECT MAX(o.last_seen_at) AS observed_at FROM supplier_offers o
          JOIN supplier_products p ON p.id=o.supplier_product_id WHERE p.supplier_id=%s""", (sid,)).fetchone()
        if latest["observed_at"] is not None and observed_at < latest["observed_at"]:
            raise ValueError("Снимок старше уже импортированных данных поставщика")
        imported_ids = []
        run = conn.execute("INSERT INTO supplier_sync_runs(supplier_id,status,sync_job_id) VALUES (%s,'running',%s) RETURNING id", (sid, sync_job_id)).fetchone()
        run_id = run["id"]
        try:
            for cat in categories:
                conn.execute("""
                  INSERT INTO supplier_categories(supplier_id,external_id,parent_external_id,name,path)
                  VALUES (%s,%s,%s,%s,%s)
                  ON CONFLICT(supplier_id,external_id) DO UPDATE SET parent_external_id=EXCLUDED.parent_external_id,
                    name=EXCLUDED.name,path=EXCLUDED.path,updated_at=now()
                """, (sid, cat.external_id, cat.parent_external_id, cat.name, jsonb(list(cat.path))))
            for offer in offers:
                p = offer.product
                prod = conn.execute("""
                  INSERT INTO supplier_products(supplier_id,external_id,mpn,brand,name,localized_name,product_name,gtin,
                    category_external_id,condition,warranty,vat_percent,country_code,catalog_path,weight_kg,width_m,
                    height_m,depth_m,volume_m3,units,imported_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                  ON CONFLICT(supplier_id,external_id) DO UPDATE SET mpn=EXCLUDED.mpn,brand=EXCLUDED.brand,
                    name=EXCLUDED.name,localized_name=EXCLUDED.localized_name,product_name=EXCLUDED.product_name,gtin=EXCLUDED.gtin,
                    category_external_id=EXCLUDED.category_external_id,condition=EXCLUDED.condition,warranty=EXCLUDED.warranty,
                    vat_percent=EXCLUDED.vat_percent,country_code=EXCLUDED.country_code,catalog_path=EXCLUDED.catalog_path,
                    weight_kg=EXCLUDED.weight_kg,width_m=EXCLUDED.width_m,height_m=EXCLUDED.height_m,
                    depth_m=EXCLUDED.depth_m,volume_m3=EXCLUDED.volume_m3,units=EXCLUDED.units,
                    is_active=TRUE,imported_at=now() RETURNING id
                """, (sid,p.external_id,p.mpn,p.brand,p.name,p.localized_name,p.product_name,p.gtin,p.category_external_id,
                      p.condition,p.warranty,p.vat_percent,p.country_code,jsonb(list(p.catalog_path)),p.weight_kg,
                      p.width_m,p.height_m,p.depth_m,p.volume_m3,p.units)).fetchone()
                evidence = {stock.location_id or "": stock.availability.evidence()
                            for stock in offer.stock if stock.availability is not None}
                conn.execute("""UPDATE supplier_products SET source_payload=jsonb_set(
                  source_payload, '{availability_v1}',
                  COALESCE(source_payload->'availability_v1','{}'::jsonb) || jsonb_build_object(%s::text,%s::jsonb))
                  WHERE id=%s""", (shipment_city, jsonb(evidence), prod["id"]))
                if source_evidence:
                    conn.execute("""UPDATE supplier_products SET source_payload=jsonb_set(
                      source_payload, '{import_v1}',
                      COALESCE(source_payload->'import_v1','{}'::jsonb) || jsonb_build_object(%s::text,%s::jsonb))
                      WHERE id=%s""", (shipment_city, jsonb(source_evidence(p.external_id) | {"observed_at": observed_at.isoformat()}), prod["id"]))
                    conn.execute("""INSERT INTO supplier_product_content(supplier_product_id,properties)
                      VALUES (%s,%s) ON CONFLICT(supplier_product_id) DO UPDATE SET
                      properties=EXCLUDED.properties,updated_at=now()""",
                      (prod["id"], jsonb([{"name": prop.name, "value": prop.value,
                       "type": prop.value_type, "unit": prop.unit, "description": prop.description}
                       for prop in content[p.external_id].properties])))
                legacy_observation = getattr(adapter, "legacy_price_observation", None)
                if legacy_observation:
                    conn.execute("""UPDATE supplier_products SET source_payload=jsonb_set(
                      source_payload, '{legacy_price_v1}',
                      COALESCE(source_payload->'legacy_price_v1','{}'::jsonb) || jsonb_build_object(%s::text,%s::jsonb))
                      WHERE id=%s""", (shipment_city, jsonb(legacy_observation(p.external_id)), prod["id"]))
                # Do not let a previous profile's provenance qualify a later legacy import.
                if not source_evidence:
                    conn.execute("""UPDATE supplier_products SET source_payload=
                      source_payload #- ARRAY['import_v1',%s::text] WHERE id=%s""", (shipment_city, prod["id"]))
                offer_row = conn.execute("""
                  INSERT INTO supplier_offers(supplier_product_id,shipment_city,available_for_order,min_order_quantity,
                    multiplicity,must_keep_rrc,discount_b2b,last_seen_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                  ON CONFLICT(supplier_product_id,shipment_city) DO UPDATE SET available_for_order=EXCLUDED.available_for_order,
                    min_order_quantity=EXCLUDED.min_order_quantity,multiplicity=EXCLUDED.multiplicity,
                    must_keep_rrc=EXCLUDED.must_keep_rrc,discount_b2b=EXCLUDED.discount_b2b,last_seen_at=EXCLUDED.last_seen_at
                  RETURNING id
                """, (prod["id"],offer.shipment_city,offer.available_for_order,offer.min_order_quantity,
                      offer.multiplicity,offer.must_keep_rrc,offer.discount_b2b,observed_at)).fetchone()
                oid = offer_row["id"]
                imported_ids.append(oid)
                # The application role can UPDATE these tables, but cannot DELETE.
                conn.execute("""UPDATE supplier_offer_prices SET amount=NULL,currency=NULL WHERE offer_id=%s
                  AND price_type <> ALL(%s::text[])""", (oid, [p.price_type for p in offer.prices]))
                conn.execute("""UPDATE supplier_offer_stocks SET quantity=NULL,can_reserve=FALSE,
                  quantity_is_lower_bound=FALSE WHERE offer_id=%s
                  AND location_id <> ALL(%s::text[])""", (oid, [s.location_id or "" for s in offer.stock]))
                for price in offer.prices:
                    conn.execute("""INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency,observed_at)
                      VALUES (%s,%s,%s,%s,%s) ON CONFLICT(offer_id,price_type) DO UPDATE SET
                      amount=EXCLUDED.amount,currency=EXCLUDED.currency,observed_at=EXCLUDED.observed_at""",
                      (oid,price.price_type,price.amount,price.currency,observed_at))
                    history = conn.execute("""INSERT INTO supplier_price_history(offer_id,price_type,amount,currency)
                        VALUES (%s,%s,%s,%s) RETURNING id""", (oid,price.price_type,price.amount,price.currency))
                    if fx_batch is not None and price.price_type in ("order", "price_list") and price.amount is not None:
                        if price.currency != "RUB":
                            raise ValueError("FX batch requires direct RUB procurement")
                        provenance_rows.append({"history_id": history.fetchone()["id"],
                                                "raw": raw_price_text(price.amount)})
                for stock in offer.stock:
                    loc = stock.location_id or ""
                    conn.execute("""INSERT INTO supplier_offer_stocks(offer_id,location_id,location_type,description,
                      quantity,quantity_is_lower_bound,can_reserve,departure_date,arrival_date,delivery_date,observed_at)
                      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(offer_id,location_id) DO UPDATE SET
                      location_type=EXCLUDED.location_type,description=EXCLUDED.description,quantity=EXCLUDED.quantity,
                      quantity_is_lower_bound=EXCLUDED.quantity_is_lower_bound,can_reserve=EXCLUDED.can_reserve,
                      departure_date=EXCLUDED.departure_date,arrival_date=EXCLUDED.arrival_date,
                      delivery_date=EXCLUDED.delivery_date,observed_at=EXCLUDED.observed_at""",
                      (oid,loc,stock.location_type,stock.description,stock.quantity,stock.quantity_is_lower_bound,
                       stock.can_reserve,stock.departure_date,stock.arrival_date,stock.delivery_date,observed_at))
                    conn.execute("INSERT INTO supplier_stock_history(offer_id,location_id,quantity,quantity_is_lower_bound,can_reserve) VALUES (%s,%s,%s,%s,%s)",
                                 (oid,loc,stock.quantity,stock.quantity_is_lower_bound,stock.can_reserve))
            # Keep products, match decisions and history. Only this city's offers
            # are retired, and a later successful snapshot can reactivate them.
            if full_snapshot:
                conn.execute("""UPDATE supplier_offers o SET available_for_order=FALSE,last_seen_at=%s
                  FROM supplier_products p WHERE p.id=o.supplier_product_id AND p.supplier_id=%s
                  AND o.shipment_city=%s AND o.id <> ALL(%s::bigint[])""",
                  (observed_at, sid, shipment_city, imported_ids))
            if first_snapshot:
                conn.execute("""INSERT INTO price_file_imports
                  (supplier_id,profile_code,file_name,file_sha256,rows_total,rows_used,status,report)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (sid, adapter.profile_code, adapter.source_filename, source_digest, len(offers), len(offers),
                   "success" if full_snapshot else "partial",
                   jsonb({"source_observed_at": observed_at.isoformat(), "shipment_city": shipment_city})))
            conn.execute("""UPDATE supplier_sync_runs SET status='success',finished_at=now(),categories_count=%s,
              products_count=%s,offers_count=%s,is_complete=%s WHERE id=%s""",
              (len(categories),len({o.external_product_id for o in offers}),len(offers),full_snapshot,run_id))
            if fx_batch is not None:
                finish_batch(conn, fx_batch, run_id, provenance_rows)
        except Exception as exc:
            # Исключение откатывает транзакцию целиком; отдельная запись failed делается ниже.
            raise
    return {"supplier": adapter.supplier_code, "categories": len(categories),
            "products": len({o.external_product_id for o in offers}), "offers": len(offers)}


def _record_failure(adapter, error, environment="test", config=None, sync_job_id=None):
    """Best-effort audit row in a separate transaction after import rollback."""
    try:
        with connect() as conn:
            row = conn.execute("""
              INSERT INTO suppliers(code,name,adapter_code,environment,config)
              VALUES (%s,%s,%s,%s,%s)
              ON CONFLICT(code) DO UPDATE SET updated_at=now() RETURNING id
            """, (adapter.supplier_code, getattr(adapter, "supplier_name", None) or ("OCS" if adapter.supplier_code == "ocs" else adapter.supplier_code.upper()),
                  getattr(adapter, "adapter_code", None) or adapter.supplier_code,
                  environment, jsonb(config or {}))).fetchone()
            conn.execute("""INSERT INTO supplier_sync_runs(supplier_id,status,finished_at,error,is_complete,sync_job_id)
              VALUES (%s,'failed',now(),%s,FALSE,%s)""", (row["id"], type(error).__name__, sync_job_id))
    except Exception:
        # Не скрываем исходную ошибку импорта из-за недоступности журнала.
        pass

def import_supplier(adapter, shipment_city: str, *, environment="test", config=None, sync_job_id=None):
    try:
        return _import_supplier(adapter, shipment_city, environment=environment, config=config, sync_job_id=sync_job_id)
    except Exception as exc:
        _record_failure(adapter, exc, environment=environment, config=config, sync_job_id=sync_job_id)
        raise
