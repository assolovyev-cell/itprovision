"""Общий транзакционный импорт для любого SupplierAdapter."""
from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable
from db import connect, jsonb


def _decimal(value):
    return value if value is None else Decimal(value)


def _import_supplier(adapter, shipment_city: str, *, environment="test", config=None, sync_job_id=None):
    # Получаем и валидируем полный ответ ДО открытия транзакции записи.
    categories = tuple(adapter.get_categories())
    category_ids = tuple(c.external_id for c in categories if not any(x.parent_external_id == c.external_id for x in categories))
    if not category_ids:
        raise ValueError(f"Поставщик {adapter.supplier_code}: нет конечных категорий")
    offers = tuple(adapter.get_offers(category_ids, shipment_city))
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
        for price in offer.prices:
            if price.amount is not None and price.amount < 0:
                raise ValueError("Отрицательная цена")
            if price.amount is not None and not price.currency:
                raise ValueError("У цены отсутствует валюта")

    with connect() as conn:
        supplier = conn.execute("""
          INSERT INTO suppliers(code,name,adapter_code,environment,config)
          VALUES (%s,%s,%s,%s,%s)
          ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name, adapter_code=EXCLUDED.adapter_code,
            environment=EXCLUDED.environment, config=EXCLUDED.config, updated_at=now()
          RETURNING id
        """, (adapter.supplier_code, getattr(adapter, "supplier_name", None) or ("OCS" if adapter.supplier_code == "ocs" else adapter.supplier_code.upper()),
              getattr(adapter, "adapter_code", None) or adapter.supplier_code,
              environment, jsonb(config or {}))).fetchone()
        sid = supplier["id"]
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
                offer_row = conn.execute("""
                  INSERT INTO supplier_offers(supplier_product_id,shipment_city,available_for_order,min_order_quantity,
                    multiplicity,must_keep_rrc,discount_b2b,last_seen_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,now())
                  ON CONFLICT(supplier_product_id,shipment_city) DO UPDATE SET available_for_order=EXCLUDED.available_for_order,
                    min_order_quantity=EXCLUDED.min_order_quantity,multiplicity=EXCLUDED.multiplicity,
                    must_keep_rrc=EXCLUDED.must_keep_rrc,discount_b2b=EXCLUDED.discount_b2b,last_seen_at=now()
                  RETURNING id
                """, (prod["id"],offer.shipment_city,offer.available_for_order,offer.min_order_quantity,
                      offer.multiplicity,offer.must_keep_rrc,offer.discount_b2b)).fetchone()
                oid = offer_row["id"]
                for price in offer.prices:
                    conn.execute("""INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency,observed_at)
                      VALUES (%s,%s,%s,%s,now()) ON CONFLICT(offer_id,price_type) DO UPDATE SET
                      amount=EXCLUDED.amount,currency=EXCLUDED.currency,observed_at=now()""",
                      (oid,price.price_type,price.amount,price.currency))
                    conn.execute("INSERT INTO supplier_price_history(offer_id,price_type,amount,currency) VALUES (%s,%s,%s,%s)",
                                 (oid,price.price_type,price.amount,price.currency))
                for stock in offer.stock:
                    loc = stock.location_id or ""
                    conn.execute("""INSERT INTO supplier_offer_stocks(offer_id,location_id,location_type,description,
                      quantity,quantity_is_lower_bound,can_reserve,departure_date,arrival_date,delivery_date,observed_at)
                      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()) ON CONFLICT(offer_id,location_id) DO UPDATE SET
                      location_type=EXCLUDED.location_type,description=EXCLUDED.description,quantity=EXCLUDED.quantity,
                      quantity_is_lower_bound=EXCLUDED.quantity_is_lower_bound,can_reserve=EXCLUDED.can_reserve,
                      departure_date=EXCLUDED.departure_date,arrival_date=EXCLUDED.arrival_date,
                      delivery_date=EXCLUDED.delivery_date,observed_at=now()""",
                      (oid,loc,stock.location_type,stock.description,stock.quantity,stock.quantity_is_lower_bound,
                       stock.can_reserve,stock.departure_date,stock.arrival_date,stock.delivery_date))
                    conn.execute("INSERT INTO supplier_stock_history(offer_id,location_id,quantity,quantity_is_lower_bound,can_reserve) VALUES (%s,%s,%s,%s,%s)",
                                 (oid,loc,stock.quantity,stock.quantity_is_lower_bound,stock.can_reserve))
            conn.execute("""UPDATE supplier_sync_runs SET status='success',finished_at=now(),categories_count=%s,
              products_count=%s,offers_count=%s,is_complete=TRUE WHERE id=%s""",
              (len(categories),len({o.external_product_id for o in offers}),len(offers),run_id))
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
