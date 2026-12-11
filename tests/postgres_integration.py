import json, logging, os, sys, time, urllib.request, subprocess
from decimal import Decimal
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from db import connect, jsonb, migrate, require_test_target
from importer import import_supplier
from ocs_client import OcsClient
from ocs_adapter import OcsAdapter
from adapters.test_supplier import TestSupplierAdapter
from matching import run_matching, set_manual_match
from pricing import run_pricing
from supplier_registry import create_supplier, get_supplier, list_suppliers, set_supplier_enabled, save_connection, save_sync_settings
from scheduler_service import enqueue_due_jobs
from worker import enqueue_manual_job, run_once

BASE = os.getenv("OCS_BASE_URL", "http://mock-ocs:8099")
def scenario(name):
    req = urllib.request.Request(BASE + "/__mock/scenario", data=json.dumps({"scenario": name}).encode(),
        headers={"Content-Type":"application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).read()
def counts():
    with connect() as c:
        return {t: c.execute(f"SELECT count(*) AS n FROM {t}").fetchone()["n"] for t in
            ("suppliers","supplier_categories","master_products","supplier_products","supplier_offers","supplier_offer_prices","supplier_offer_stocks","supplier_sync_runs","product_match_decisions","product_match_events","pricing_rules","pricing_calculations","master_product_prices","master_product_price_history","supplier_connections","supplier_sync_settings","sync_jobs","sync_scheduler_state","master_categories","master_product_categories","supplier_category_mappings","connector_requests")}
def run_api_checks():
    """HTTP-слой 0.6.4 поверх работающего ядра: T-01…T-10."""
    import os as _os
    _os.environ["API_TOKEN_SECRET"] = "integration-test-secret"
    _os.environ["API_RATE_LIMIT_EVENTS"] = "100"
    from fastapi.testclient import TestClient
    import api as api_module
    import api_service

    admin_password = "integration-admin-password"
    operator_password = "integration-operator-password"
    with connect() as conn:
        api_service.create_user(conn, username="api-admin", password=admin_password, role="admin")
        api_service.create_user(conn, username="api-operator", password=operator_password, role="operator")

    client = TestClient(api_module.app)
    supplier_id = None
    try:
        # A6-FIX-02: actual PostgreSQL readiness after migrations.
        ready = client.get("/api/v1/ready")
        assert ready.status_code == 200 and ready.json() == {"status": "ready"}, ready.text
        print("OK: API readiness with real PostgreSQL and migration 010")
        # T-01: вход с верными и неверными учётными данными
        issued = client.post("/api/v1/auth/token", json={"username": "api-admin", "password": admin_password})
        assert issued.status_code == 200, issued.text
        admin_headers = {"Authorization": "Bearer " + issued.json()["access_token"]}
        wrong = client.post("/api/v1/auth/token", json={"username": "api-admin", "password": "wrong-password"})
        assert wrong.status_code == 401, wrong.text
        operator_issued = client.post("/api/v1/auth/token", json={"username": "api-operator", "password": operator_password})
        assert operator_issued.status_code == 200, operator_issued.text
        operator_headers = {"Authorization": "Bearer " + operator_issued.json()["access_token"]}

        # PUB-01: единый справочник категорий, настройки публикации и назначения master product.
        category = client.post("/api/v1/categories", json={"code":"itp-publish-test","name":"Тестовая категория","publish_enabled":True}, headers=admin_headers)
        assert category.status_code == 201, category.text
        category_id = category.json()["id"]
        with connect() as conn:
            publish_product = conn.execute("""SELECT mp.id,sp.supplier_id,sp.category_external_id,o.id AS offer_id FROM master_products mp
              JOIN supplier_products sp ON sp.master_product_id=mp.id AND sp.is_active=TRUE AND sp.category_external_id IS NOT NULL
              JOIN product_match_decisions md ON md.supplier_product_id=sp.id AND md.status IN ('new_master','auto_matched','manual')
              JOIN supplier_offers o ON o.supplier_product_id=sp.id AND o.available_for_order IS DISTINCT FROM FALSE
                AND (o.min_order_quantity IS NULL OR o.min_order_quantity<=1)
                AND (o.multiplicity IS NULL OR o.multiplicity<=1)
              JOIN supplier_offer_stocks st ON st.offer_id=o.id AND st.quantity>0
                AND st.can_reserve IS DISTINCT FROM FALSE AND st.observed_at>now()-interval '12 hours'
              JOIN suppliers s ON s.id=sp.supplier_id AND s.is_active=TRUE AND s.code='ocs'
              WHERE NOT EXISTS (SELECT 1 FROM supplier_products other
                JOIN supplier_offers oo ON oo.supplier_product_id=other.id
                WHERE other.master_product_id=mp.id AND oo.id<>o.id)
              ORDER BY s.priority,mp.id LIMIT 1""").fetchone()
        assert publish_product is not None, "Нет тестового товара с доступным остатком"
        master_id = publish_product["id"]
        supplier_id_for_mapping = publish_product["supplier_id"]
        # Regression: stale preferred 'order' price must not hide a fresh
        # lower-precedence 'price_list' price in Publisher's selector.
        with connect() as conn:
            conn.execute("""UPDATE supplier_offer_prices SET observed_at=now()-interval '2 days'
                WHERE offer_id=%s AND price_type='order'""", (publish_product["offer_id"],))
            conn.execute("""INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency,observed_at)
                VALUES (%s,'price_list',123.45,'RUB',now())
                ON CONFLICT(offer_id,price_type) DO UPDATE SET amount=EXCLUDED.amount,
                  currency=EXCLUDED.currency,observed_at=EXCLUDED.observed_at""", (publish_product["offer_id"],))
            from creatium_connector import _eligible_offers, _select_offer
            from datetime import datetime, timezone
            offers = _eligible_offers(conn, int(master_id), datetime.now(timezone.utc))
            selected = _select_offer(conn, int(master_id), offers, "RUB", datetime.now(timezone.utc))
            assert selected and selected["offer_id"] == publish_product["offer_id"], selected
            assert Decimal(str(selected["procurement_price"])) == Decimal("123.45"), selected
        supplier_id_for_mapping = publish_product["supplier_id"]
        source_category_id = publish_product["category_external_id"]
        mapped = client.put(f"/api/v1/suppliers/{supplier_id_for_mapping}/category-mappings",
            json={"mappings":[{"supplier_category_external_id":source_category_id,"master_category_id":category_id}]},
            headers=admin_headers)
        assert mapped.status_code == 200 and mapped.json()["mappings_count"] == 1, mapped.text
        mappings_read = client.get(f"/api/v1/suppliers/{supplier_id_for_mapping}/category-mappings",headers=admin_headers)
        assert mappings_read.status_code == 200 and any(x["master_category_id"] == category_id for x in mappings_read.json()), mappings_read.text
        settings = client.put("/api/v1/publisher/settings", json={"enabled":True,"currency":"RUB"}, headers=admin_headers)
        assert settings.status_code == 200 and settings.json()["enabled"] is True, settings.text
        eligibility = client.get(f"/api/v1/publisher/products/{master_id}/eligibility", headers=admin_headers)
        assert eligibility.status_code == 200 and eligibility.json()["eligible"] is True, eligibility.text
        _os.environ["CREATIUM_CONNECTOR_TOKEN"] = "connector-integration-token"
        _os.environ["CREATIUM_CONNECTOR_HMAC_SECRET"] = "connector-integration-secret"
        import hashlib as _hashlib, hmac as _hmac
        connector_body = json.dumps({"limit":20,"skip":0},separators=(",",":")).encode()
        connector_sig = _hmac.new(_os.environ["CREATIUM_CONNECTOR_HMAC_SECRET"].encode(),connector_body,_hashlib.sha256).hexdigest()
        unauth = client.post("/creatium/connector/products", content=connector_body, headers={"Content-Type":"application/json"})
        assert unauth.status_code == 401, unauth.text
        connected = client.post("/creatium/connector/products", content=connector_body, headers={
            "Content-Type":"application/json","X-ITProvision-Token":_os.environ["CREATIUM_CONNECTOR_TOKEN"],
            "X-ITProvision-Signature":connector_sig})
        assert connected.status_code == 200, connected.text
        assert connected.json()["totalCount"] >= 1 and any(x["master_product_id"] == str(master_id) for x in connected.json()["rows"]), connected.text
        assert connected.json()["rows"][0]["price_status"] in ("active","request","pending")
        # SEC-01: seed newest content with approved and forbidden values.
        with connect() as conn:
            sp = conn.execute("""SELECT id FROM supplier_products WHERE master_product_id=%s
                ORDER BY id LIMIT 1""", (master_id,)).fetchone()["id"]
            props = [{"name":"CPU Model","value":"Intel Xeon Gold 6430"},
                     {"name":"RAM Capacity","value":"512 GB"},
                     {"name":"supplier_name","value":"SEC01_PRIVATE_SUPPLIER"},
                     {"name":"purchase_price","value":"SEC01_PRIVATE_COST"},
                     {"name":"api_token","value":"SEC01_PRIVATE_TOKEN"},
                     {"name":"Description","value":"SEC01_PRIVATE_DESCRIPTION"}]
            conn.execute("""INSERT INTO supplier_product_content(supplier_product_id,properties,updated_at)
                VALUES (%s,%s,now()) ON CONFLICT(supplier_product_id) DO UPDATE
                SET properties=EXCLUDED.properties,updated_at=EXCLUDED.updated_at""", (sp,jsonb(props)))
        def public_dataset(dataset, filters):
            body = json.dumps({"properties":filters,"limit":100},separators=(",",":")).encode()
            sig = _hmac.new(_os.environ["CREATIUM_CONNECTOR_HMAC_SECRET"].encode(),body,_hashlib.sha256).hexdigest()
            response=client.post("/creatium/connector/"+dataset,content=body,headers={
                "Content-Type":"application/json","X-ITProvision-Token":_os.environ["CREATIUM_CONNECTOR_TOKEN"],
                "X-ITProvision-Signature":sig})
            assert response.status_code==200, response.status_code
            assert "SEC01_PRIVATE_" not in response.text
            return response.json()["rows"]
        product_rows=public_dataset("products",{"master_product_id":str(master_id)})
        props_rows=public_dataset("product_properties",{"product_sku":f"ITP-{master_id}"})
        assert len(product_rows)==1
        expected=[("Модель процессора","Intel Xeon Gold 6430"),("Объём оперативной памяти","512 GB")]
        assert [(x["name"],x["value"]) for x in props_rows]==expected
        assert product_rows[0]["specs"]=="\n".join(f"- **{n}**: {v}" for n,v in expected)
        print("OK: SEC-01 HTTP public projection, canary exclusion and dataset parity")
        disabled_category = client.patch(f"/api/v1/categories/{category_id}", json={"publish_enabled":False}, headers=admin_headers)
        assert disabled_category.status_code == 200, disabled_category.text
        connected_hidden = client.post("/creatium/connector/products", content=connector_body, headers={
            "Content-Type":"application/json","X-ITProvision-Token":_os.environ["CREATIUM_CONNECTOR_TOKEN"],
            "X-ITProvision-Signature":connector_sig})
        assert connected_hidden.status_code == 200 and connected_hidden.json()["totalCount"] == 0, connected_hidden.text
        with connect() as conn:
            journal_count = conn.execute("SELECT count(*) AS n FROM connector_requests WHERE dataset='products'").fetchone()["n"]
        assert journal_count >= 3, journal_count
        print("OK: unified master categories, supplier-category mapping, publication allow-list, stock-based Creatium filtering, HMAC auth and request journal")
        # T-02: доступ без токена и с недостаточной ролью
        assert client.get("/api/v1/me").status_code == 401
        me = client.get("/api/v1/me", headers=operator_headers)
        assert me.status_code == 200 and me.json()["role"] == "operator", me.text
        forbidden = client.post("/api/v1/suppliers", json={"code": "forbidden-supplier", "name": "Forbidden", "adapter_code": "ocs"}, headers=operator_headers)
        assert forbidden.status_code == 403, forbidden.text

        # T-03: создание поставщика и проверка в БД
        created = client.post("/api/v1/suppliers", json={"code": "api-supplier", "name": "API Supplier", "adapter_code": "ocs", "environment": "test"}, headers=admin_headers)
        assert created.status_code == 201, created.text
        supplier_id = created.json()["id"]
        with connect() as conn:
            stored = conn.execute("SELECT id, code FROM suppliers WHERE id=%s", (supplier_id,)).fetchone()
        assert stored is not None and stored["code"] == "api-supplier", stored

        # T-04: ответ списка поставщиков не содержит секретов
        connection = client.patch(f"/api/v1/suppliers/{supplier_id}/connection", json={"base_url": "https://supplier.example/api", "auth_type": "bearer", "secret_ref": "env:REGISTRY_TEST_TOKEN"}, headers=admin_headers)
        assert connection.status_code == 200, connection.text
        # D-04: подключения у нового поставщика не было — оно создаётся со значениями по умолчанию.
        assert connection.json()["timeout_seconds"] == 30, connection.text
        assert connection.json()["auth_type"] == "bearer", connection.text
        assert connection.json()["secret_type"] == "env", connection.text
        again_connection = client.patch(f"/api/v1/suppliers/{supplier_id}/connection", json={"timeout_seconds": 45}, headers=admin_headers)
        assert again_connection.status_code == 200, again_connection.text
        assert again_connection.json()["timeout_seconds"] == 45, again_connection.text
        assert again_connection.json()["secret_type"] == "env", again_connection.text
        listed = client.get("/api/v1/suppliers", headers=admin_headers).json()
        item = [entry for entry in listed["items"] if entry["id"] == supplier_id][0]
        assert "secret_ref" not in item, item
        assert item["secret_type"] == "env", item

        # A-05: расписание поставщика
        schedule = client.put(f"/api/v1/suppliers/{supplier_id}/schedule", json={"schedule_mode": "INTERVAL", "interval_minutes": 360, "timezone": "Europe/Moscow", "enabled": True}, headers=admin_headers)
        assert schedule.status_code == 200, schedule.text
        assert schedule.json()["schedule_mode"] == "INTERVAL" and schedule.json()["next_run_at"], schedule.text
        read_schedule = client.get(f"/api/v1/suppliers/{supplier_id}/schedule", headers=admin_headers)
        assert read_schedule.status_code == 200 and read_schedule.json()["interval_minutes"] == 360, read_schedule.text
        client.put(f"/api/v1/suppliers/{supplier_id}/schedule", json={"schedule_mode": "MANUAL", "enabled": False}, headers=admin_headers)

        # A-11: сопоставление и расчёт цен по явному запросу
        with connect() as conn:
            ocs_row = conn.execute("SELECT id FROM suppliers WHERE code='ocs'").fetchone()
        assert ocs_row is not None, "поставщик ocs не найден"
        ocs_id = ocs_row["id"]
        matched = client.post(f"/api/v1/suppliers/{ocs_id}/match?limit=5", headers=admin_headers)
        assert matched.status_code == 200, matched.text
        priced = client.post(f"/api/v1/suppliers/{ocs_id}/pricing", headers=admin_headers)
        assert priced.status_code == 200, priced.text

        # T-05: постановка ручного FULL_SYNC
        started = client.post(f"/api/v1/suppliers/{supplier_id}/sync", headers=admin_headers)
        assert started.status_code == 202, started.text
        job_id = started.json()["job"]["id"]
        with connect() as conn:
            job = conn.execute("SELECT status, trigger_source FROM sync_jobs WHERE id=%s", (job_id,)).fetchone()
        assert job is not None and job["status"] == "pending" and job["trigger_source"] == "api", job

        # T-06: повторная постановка при активном задании — 409, а не второй job
        conflict = client.post(f"/api/v1/suppliers/{supplier_id}/sync", headers=admin_headers)
        assert conflict.status_code == 409, conflict.text
        with connect() as conn:
            jobs_count = conn.execute("SELECT count(*) AS n FROM sync_jobs WHERE supplier_id=%s", (supplier_id,)).fetchone()["n"]
        assert jobs_count == 1, jobs_count

        # T-07: список заданий с фильтром по статусу
        jobs = client.get("/api/v1/jobs?status=pending", headers=admin_headers).json()
        assert any(entry["id"] == job_id for entry in jobs["items"]), jobs

        # T-08: отмена ожидающего задания
        cancelled = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=admin_headers)
        assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled", cancelled.text
        again = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=admin_headers)
        assert again.status_code == 409, again.text

        # T-09: мониторинг
        monitoring = client.get("/api/v1/monitoring", headers=admin_headers).json()
        for key in ("scheduler", "queue", "worker", "counters", "last_sync_run"):
            assert key in monitoring, monitoring

        # T-10: открытая документация OpenAPI
        openapi = client.get("/openapi.json")
        assert openapi.status_code == 200, openapi.text
        paths = openapi.json()["paths"]
        for path in ("/api/v1/auth/token", "/api/v1/me", "/api/v1/suppliers", "/api/v1/jobs",
                     "/api/v1/sync-runs", "/api/v1/products", "/api/v1/monitoring"):
            assert path in paths, path
    finally:
        with connect() as conn:
            if supplier_id is not None:
                conn.execute("DELETE FROM sync_jobs WHERE supplier_id=%s", (supplier_id,))
                conn.execute("DELETE FROM suppliers WHERE id=%s", (supplier_id,))
            conn.execute("DELETE FROM api_users WHERE username IN ('api-admin','api-operator')")
    print("OK: HTTP API 0.6.4 — вход, роли, CRUD поставщиков, скрытие секретов, очередь заданий, отмена, мониторинг, OpenAPI")

def run_file_price_checks():
    """Файловые поставщики (0.7.0): разбор прайса, импорт, цены в рублях, журнал разбора."""
    price_dir = os.getenv("ITPROVISION_PRICE_DIR", "/data/prices")
    from price_sources import PROFILES, get_source
    available = []
    parsed = {}
    expected_converted_by_profile = {}
    for code in sorted(PROFILES):
        try:
            source = get_source(code, price_dir=price_dir)
            source.find_file()
        except FileNotFoundError:
            continue
        from normalizer import NormalizationReport
        report = NormalizationReport(source=code)
        records = source.records(report)
        if records:
            available.append(code)
            parsed[code] = len(records)
            if code in ("softtroni", "3logic"):
                # Каждая цена не в рублях должна быть сконвертирована при импорте.
                expected_converted_by_profile[code] = sum(1 for record in records for price in record.prices
                                          if str(price[2]).upper() != "RUB")
    if not available:
        print("SKIP: файловые прайсы не найдены в", price_dir)
        return
    print("OK: файловые прайсы разобраны:", ", ".join(f"{code}={parsed[code]}" for code in available))
    for import_code in available:
        profile = PROFILES[import_code]
        config = {"profile": import_code, "price_dir": price_dir, "shipment_city": "Москва",
                  "rate_source": "manual",
                  "rates": {"USD": {"rate": "83.2502", "date": "2026-12-08", "source": "test_cbr_fixture"},
                            "EUR": {"rate": "89.9185", "date": "2026-12-08", "source": "test_cbr_fixture"},
                            "CNY": {"rate": "12.4330", "date": "2026-12-08", "source": "test_cbr_fixture"}}}
        with connect() as c:
            row = c.execute("""INSERT INTO suppliers(code,name,adapter_code,environment,is_active,operational_status,config)
              VALUES (%s,%s,'file_price','test',TRUE,'active',%s)
              ON CONFLICT(code) DO UPDATE SET name=EXCLUDED.name, adapter_code=EXCLUDED.adapter_code,
                config=EXCLUDED.config, updated_at=now() RETURNING id""",
                (profile.supplier_code, profile.supplier_name, jsonb(config))).fetchone()
        supplier_id = row["id"]
        save_sync_settings(supplier_id, schedule_mode="MANUAL", timezone="UTC")
        # Чистка перед проверкой: прогон может повторяться в одной тестовой БД.
        with connect() as c:
            c.execute("DELETE FROM sync_jobs WHERE supplier_id=%s", (supplier_id,))
            c.execute("DELETE FROM supplier_offers WHERE supplier_product_id IN "
                      "(SELECT id FROM supplier_products WHERE supplier_id=%s)", (supplier_id,))
            c.execute("DELETE FROM supplier_products WHERE supplier_id=%s", (supplier_id,))
            c.execute("DELETE FROM price_file_imports WHERE supplier_id=%s", (supplier_id,))
        job = enqueue_manual_job(supplier_id)
        assert job["status"] == "pending", job
        # Fixed CBR table values above; reconstructed fixture, not a live rate.
        from unittest.mock import patch
        with patch("currency_rates._today", return_value="2026-12-08"):
            assert run_once(worker_id="integration-worker") is True
        with connect() as c:
            job_row = c.execute("SELECT status FROM sync_jobs WHERE id=%s", (job["id"],)).fetchone()
            products = c.execute("SELECT count(*) n FROM supplier_products sp WHERE sp.supplier_id=%s", (supplier_id,)).fetchone()["n"]
            prices = c.execute("""SELECT sop.currency, sop.price_type FROM supplier_offer_prices sop
              JOIN supplier_offers so ON so.id=sop.offer_id
              JOIN supplier_products sp ON sp.id=so.supplier_product_id
              WHERE sp.supplier_id=%s""", (supplier_id,)).fetchall()
            journal = c.execute("""SELECT profile_code,file_name,rows_used,rows_skipped,prices_converted,status
              FROM price_file_imports WHERE supplier_id=%s ORDER BY id DESC LIMIT 1""", (supplier_id,)).fetchone()
            adapter_row = c.execute("SELECT adapter_code FROM suppliers WHERE id=%s", (supplier_id,)).fetchone()
        assert job_row["status"] == "success", job_row
        assert products == parsed[import_code], (products, parsed[import_code])
        if import_code in ("h3c", "servers_stock"):
            assert not prices, "stock-only profile must not create prices"
            with connect() as c:
                stocks = c.execute("""SELECT count(*) n FROM supplier_offer_stocks st
                    JOIN supplier_offers o ON o.id=st.offer_id
                    JOIN supplier_products p ON p.id=o.supplier_product_id WHERE p.supplier_id=%s""", (supplier_id,)).fetchone()["n"]
            assert stocks > 0, "stock-only profile must import stock records"
        else:
            assert prices, "цены не записаны"
        assert all(row["currency"] == "RUB" for row in prices), prices[:3]
        assert journal and journal["profile_code"] == import_code, journal
        assert journal["rows_used"] == products, (journal, products)
        # D-07: журнал обязан показывать реальное число конвертаций валютных цен.
        assert journal["prices_converted"] == expected_converted_by_profile.get(import_code, 0), (journal, expected_converted)
        # D-05: импорт не должен перетирать тип адаптера поставщика.
        assert adapter_row["adapter_code"] == "file_price", adapter_row
        print(f"OK: файловый поставщик {profile.supplier_code} — {products} товаров, записей цен {len(prices)},",
              f"журнал разбора {journal['status']} (пропущено {journal['rows_skipped']},",
              f"конвертировано {journal['prices_converted']})")


def run_commercial_integration_checks():
    """COM-04–06 native-RUB slice. Only synthetic offers in the isolated test DB."""
    from datetime import datetime, timezone
    import creatium_connector as cc
    from api import _connector_db_response
    with connect() as c:
        assert c.execute("SELECT current_database() AS name").fetchone()["name"] == "itprovision_test"
        mid = c.execute("INSERT INTO master_products(canonical_name,mpn,brand,normalized_brand) VALUES ('COM fixture','COM-001','COM','COM') RETURNING id").fetchone()['id']
        category = c.execute("INSERT INTO master_categories(code,name,publish_enabled) VALUES ('com-fixture','COM fixture',TRUE) RETURNING id").fetchone()['id']
        c.execute("INSERT INTO master_product_categories(master_product_id,category_id) VALUES (%s,%s)",(mid,category))
        c.execute("UPDATE publisher_settings SET enabled=TRUE,currency='RUB' WHERE id=1")
        suppliers=[]; offers=[]; rules=[]
        for suffix,cost in [('a',100),('b',120)]:
            sid=c.execute("INSERT INTO suppliers(code,name,adapter_code,environment,reliability_score) VALUES (%s,%s,'ocs','test',0.5) RETURNING id",('com-fixture-'+suffix,'Synthetic '+suffix)).fetchone()['id']
            sp=c.execute("INSERT INTO supplier_products(supplier_id,master_product_id,external_id,brand,name,vat_percent) VALUES (%s,%s,%s,'COM','COM fixture',20) RETURNING id",(sid,mid,suffix)).fetchone()['id']
            c.execute("""INSERT INTO product_match_decisions(supplier_product_id,master_product_id,status,confidence,method,algorithm_version,explanation)
                VALUES (%s,%s,'manual',1,'integration','0.5.0','COM synthetic fixture')""",(sp,mid))
            oid=c.execute("""INSERT INTO supplier_offers(supplier_product_id,shipment_city,available_for_order,min_order_quantity,multiplicity,must_keep_rrc,lead_time_days)
                VALUES (%s,'Москва',TRUE,1,1,FALSE,1) RETURNING id""",(sp,)).fetchone()['id']
            c.execute("INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency) VALUES (%s,'order',%s,'RUB')",(oid,cost))
            c.execute("INSERT INTO supplier_offer_stocks(offer_id,location_id,quantity,can_reserve) VALUES (%s,'COM-WH',5,TRUE)",(oid,))
            rid=c.execute("""INSERT INTO pricing_rules(name,scope_type,scope_key,currency,markup_percent,rounding_step,max_price)
                VALUES (%s,'supplier',%s,'RUB',10,1,%s) RETURNING id""",('COM '+suffix,str(sid),90 if suffix=='a' else None)).fetchone()['id']
            suppliers.append(sid);offers.append(oid);rules.append(rid)
        # Currency-scoped recalc must not invalidate an unrelated currency.
        c.execute("INSERT INTO master_product_prices(master_product_id,currency,retail_price,status) VALUES (%s,'USD',10,'active')",(mid,))
    def public_row():
        response=_connector_db_response('products',{'limit':1,'properties':{'master_product_id':str(mid)}},0)
        assert response.status_code==200, response.body
        rows=json.loads(response.body)['rows']
        assert len(rows)<=1,rows
        return rows[0] if rows else None
    def assert_public(expected):
        row=public_row();assert row is not None,row
        if expected is None:
            assert row['price'] is None and row['price_status']=='request',row
        else:
            assert Decimal(str(row['price']))==Decimal(str(expected)) and row['price_status']=='active',row
        assert not ({'commercial_snapshot_v1','procurement_price','supplier_id','selected_offer_id','rule_id'} & set(row)),row
    try:
        assert run_pricing(master_product_ids=[mid],currency='RUB')['calculated']==1
        with connect() as c:
            pp=c.execute("""SELECT pp.*,pc.explanation FROM master_product_prices pp JOIN pricing_calculations pc ON pc.id=pp.calculation_id
                WHERE pp.master_product_id=%s AND pp.currency='RUB'""",(mid,)).fetchone()
            assert pp['selected_offer_id']==offers[1] and pp['retail_price']==Decimal(132),pp
            assert 'commercial_snapshot_v1' in pp['explanation']
            assert c.execute("SELECT status FROM master_product_prices WHERE master_product_id=%s AND currency='USD'",(mid,)).fetchone()['status']=='active'
            elig=cc.product_eligibility(c,mid)
            assert elig['selected_offer_id']==offers[1] and elig['price_status']=='active',elig
        assert_public(132)
        # Old stored price cannot be issued after cost changes, even before recalculation.
        with connect() as c:
            c.execute("UPDATE supplier_offer_prices SET amount=200,observed_at=now() WHERE offer_id=%s AND price_type='order'",(offers[1],))
        assert_public(None)
        assert run_pricing(master_product_ids=[mid],currency='RUB')['calculated']==1
        assert_public(220)
        with connect() as c:
            c.execute("UPDATE pricing_rules SET markup_percent=11 WHERE id=%s",(rules[1],))
        assert_public(None)
        assert run_pricing(master_product_ids=[mid],currency='RUB')['calculated']==1
        assert_public(222)
        with connect() as c:
            c.execute("UPDATE supplier_offers SET must_keep_rrc=TRUE WHERE id=%s",(offers[1],))
            c.execute("INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency) VALUES (%s,'end_user',300,'RUB')",(offers[1],))
        assert_public(None)
        assert run_pricing(master_product_ids=[mid],currency='RUB')['calculated']==1
        assert_public(300)
        # Stale preferred price must not hide a current lower-precedence one.
        with connect() as c:
            c.execute("UPDATE supplier_offer_prices SET observed_at=now()-interval '2 days' WHERE offer_id=%s AND price_type='order'",(offers[1],))
            c.execute("INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency) VALUES (%s,'price_list',180,'RUB')",(offers[1],))
        assert_public(None)
        assert run_pricing(master_product_ids=[mid],currency='RUB')['calculated']==1
        assert_public(300)
        # Provenance of an eligible file-price competitor is unknown; no FX bypass.
        with connect() as c:
            c.execute("UPDATE suppliers SET adapter_code='file_price' WHERE id=%s",(suppliers[0],))
        assert_public(None)
        with connect() as c:
            c.execute("UPDATE suppliers SET adapter_code='ocs' WHERE id=%s",(suppliers[0],))
            c.execute("UPDATE master_categories SET publish_enabled=FALSE WHERE id=%s",(category,))
        assert public_row() is None
        with connect() as c:
            c.execute("UPDATE master_categories SET publish_enabled=TRUE WHERE id=%s",(category,))
            c.execute("UPDATE supplier_offer_stocks SET quantity=0 WHERE offer_id=ANY(%s)",(offers,))
        assert public_row() is None
        with connect() as c:
            n=c.execute("SELECT count(*) n FROM master_product_price_history WHERE master_product_id=%s AND currency='RUB'",(mid,)).fetchone()['n']
            assert n==5,n
    finally:
        with connect() as c:
            c.execute("DELETE FROM master_products WHERE id=%s",(mid,))
            c.execute("DELETE FROM suppliers WHERE id=ANY(%s)",(suppliers,))
            c.execute("DELETE FROM pricing_rules WHERE id=ANY(%s)",(rules,))
            c.execute("DELETE FROM master_categories WHERE id=%s",(category,))
    print("OK: COM native-RUB selection, snapshot gating, current cost/rule/RRP, currency scope, publication eligibility and history")


def run_fx_cache_checks():
    """New foundation integration assertions; only in the isolated test DB."""
    from unittest.mock import patch
    from currency_rates import CBR_CACHE_SOURCE, Rate, cached_rate, store_rates
    day = "2026-12-08"
    code = "XTS"  # ISO reserved test currency, never a real market rate
    namespaces = ("cbr", "synthetic_other_supplier", CBR_CACHE_SOURCE)
    with connect() as c:
        assert c.execute("SELECT current_database() AS name").fetchone()["name"] == "itprovision_test"
        c.execute("DELETE FROM currency_rates WHERE currency=%s AND as_of=%s AND source=ANY(%s)",
                  (code, day, list(namespaces)))
        for source in namespaces[:2]:
            c.execute("INSERT INTO currency_rates(currency,rate,source,as_of) VALUES (%s,%s,%s,%s)",
                      (code, Decimal("999"), source, day))
    try:
        with patch("currency_rates._today", return_value=day):
            assert cached_rate(code, day) is None, "legacy/other source must not be used"
            store_rates({code: Rate(code, Decimal("83.2502"), "cbr", day)}, source="cbr")
            actual = cached_rate(code, day)
            assert actual is not None and actual.rate == Decimal("83.2502"), actual
            assert actual.source == "cbr" and actual.as_of == day, actual
        with patch("currency_rates._today", return_value="2026-12-11"):
            assert cached_rate(code, day) is None, "TTL exactly 72h must reject cache"
        with connect() as c:
            rows = c.execute("SELECT source,rate FROM currency_rates WHERE currency=%s AND as_of=%s",
                             (code, day)).fetchall()
        by_source = {r["source"]: r["rate"] for r in rows}
        assert by_source["cbr"] == Decimal("999")
        assert by_source["synthetic_other_supplier"] == Decimal("999")
        assert by_source[CBR_CACHE_SOURCE] == Decimal("83.2502")
    finally:
        with connect() as c:
            c.execute("DELETE FROM currency_rates WHERE currency=%s AND as_of=%s AND source=ANY(%s)",
                      (code, day, list(namespaces)))
    print("OK: FX verified-cache isolation, legacy quarantine, persisted source and 72h TTL")


def main():
    require_test_target()
    with connect(purpose="integration"):
        pass
    logging.basicConfig(level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    print("[integration] запуск модульных тестов", flush=True)
    # Автообнаружение: список модулей жёстко не фиксируем, иначе новые
    # тесты (контроль рисков, контракт ссылок) молча выпадают из прогона.
    subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_*.py", "-v"], check=True)
    print("[integration] запуск migrate() #1", flush=True)
    migrate()
    print("[integration] запуск migrate() #2", flush=True)
    migrate()
    # Regression: a persistent DB can contain migration ledger rows from an
    # older release while scheduler tables are absent. The migration runner
    # must detect and repair that drift without dropping the volume.
    with connect() as c:
        c.execute("ALTER TABLE supplier_sync_runs DROP COLUMN IF EXISTS sync_job_id CASCADE")
        c.execute("DROP TABLE IF EXISTS sync_jobs CASCADE")
        c.execute("DROP TABLE IF EXISTS sync_scheduler_state CASCADE")
        c.execute("DROP TABLE IF EXISTS connector_requests CASCADE")
        # Publisher-specific drift: a dropped column and FK must be detected
        # even though migration 010 remains recorded as applied.
        c.execute("ALTER TABLE master_categories DROP COLUMN IF EXISTS description CASCADE")
        c.execute("ALTER TABLE supplier_category_mappings DROP CONSTRAINT IF EXISTS supplier_category_mappings_master_category_id_fkey")
    print("[integration] восстановление схемы после искусственного drift", flush=True)
    migrate()
    with connect() as c:
        assert c.execute("SELECT to_regclass('public.sync_jobs') AS t").fetchone()["t"] is not None
        assert c.execute("SELECT to_regclass('public.sync_scheduler_state') AS t").fetchone()["t"] is not None
        assert c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='supplier_sync_runs' AND column_name='sync_job_id'").fetchone()
        assert c.execute("SELECT to_regclass('public.connector_requests') AS t").fetchone()["t"] is not None
        assert c.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='master_categories' AND column_name='description'").fetchone()
        assert c.execute("SELECT 1 FROM pg_constraint WHERE conrelid='public.supplier_category_mappings'::regclass AND conname='supplier_category_mappings_master_category_id_fkey'").fetchone()
        c.execute("TRUNCATE connector_requests,master_product_categories,master_categories RESTART IDENTITY CASCADE")
        c.execute("UPDATE publisher_settings SET enabled=FALSE,currency='RUB' WHERE id=1")
        c.execute("TRUNCATE pricing_rules,product_match_events,product_match_decisions,master_products,supplier_sync_runs,supplier_stock_history,supplier_price_history,supplier_product_content,supplier_offer_stocks,supplier_offer_prices,supplier_offers,supplier_products,supplier_categories,suppliers RESTART IDENTITY CASCADE")
    print("OK: migration drift detection and scheduler/worker schema repair")
    scenario("normal")
    client = OcsClient("test-token", BASE, max_per_hour=10000, retries=2, retry_base_seconds=0.01)
    ocs = OcsAdapter(client)
    result = import_supplier(ocs, "Москва", config={"mode":"test"})
    assert result == {"supplier":"ocs","categories":13,"products":140,"offers":140}, result
    first = counts()
    assert first["supplier_products"] == 140 and first["supplier_offers"] == 140, first
    # Повторный импорт не дублирует текущие сущности.
    result2 = import_supplier(ocs, "Москва", config={"mode":"test"})
    second = counts()
    for key in ("suppliers","supplier_categories","supplier_products","supplier_offers","supplier_offer_prices","supplier_offer_stocks"):
        assert second[key] == first[key], (key, first, second)
    assert second["supplier_sync_runs"] == first["supplier_sync_runs"] + 1
    # Второй поставщик реализует тот же контракт и тот же импортный механизм.
    demo = import_supplier(TestSupplierAdapter(), "Москва")
    assert demo == {"supplier":"demo","categories":2,"products":3,"offers":3}, demo
    before_partial = counts()
    scenario("partial")
    try:
        import_supplier(ocs, "Москва")
    except Exception:
        pass
    else:
        raise AssertionError("Частичный ответ OCS должен быть отклонён")
    finally:
        # Сценарий mock общий для всего контейнера. Вернуть normal сразу после проверки,
        # иначе все последующие проверки (сопоставление, Scheduler, Worker) получат
        # усечённый каталог и упадут не по своей причине.
        scenario("normal")
    after_partial = counts()
    for key in ("supplier_products","supplier_offers","supplier_offer_prices","supplier_offer_stocks"):
        assert after_partial[key] == before_partial[key], (key,before_partial,after_partial)
    with connect() as c:
        run = c.execute("SELECT status,is_complete FROM supplier_sync_runs WHERE supplier_id=(SELECT id FROM suppliers WHERE code='ocs') ORDER BY id DESC LIMIT 1").fetchone()
        assert run["status"] == "failed" and run["is_complete"] is False
        success = c.execute("SELECT status,is_complete FROM supplier_sync_runs WHERE supplier_id=(SELECT id FROM suppliers WHERE code='ocs') AND status='success' ORDER BY id DESC LIMIT 1").fetchone()
        assert success["is_complete"] is True
        unknown = c.execute("SELECT count(*) AS n FROM supplier_offer_stocks s JOIN supplier_offers o ON o.id=s.offer_id JOIN supplier_products p ON p.id=o.supplier_product_id WHERE p.supplier_id=(SELECT id FROM suppliers WHERE code='ocs') AND s.quantity IS NULL").fetchone()["n"]
        assert unknown == 0  # отсутствие складской строки не создаёт нулевой остаток
    # Первичное сопоставление: карточки разных поставщиков не должны схлопываться по похожему названию.
    matching_result = run_matching()
    assert matching_result == {"processed":143,"new_master":143,"auto_matched":0,"review":0,"unmatched":0}, matching_result
    with connect() as c:
        master_count = c.execute("SELECT count(*) AS n FROM master_products").fetchone()["n"]
        linked_count = c.execute("SELECT count(*) AS n FROM supplier_products WHERE master_product_id IS NOT NULL").fetchone()["n"]
        assert master_count == 143 and linked_count == 143, (master_count, linked_count)
        # Добавляем карточку второго поставщика с совпадающими MPN + brand.
        source = c.execute("SELECT mpn,brand,name FROM supplier_products WHERE supplier_id=(SELECT id FROM suppliers WHERE code='ocs') ORDER BY id LIMIT 1").fetchone()
        sid = c.execute("INSERT INTO suppliers(code,name,adapter_code,environment) VALUES ('matchtest','Match Test','matchtest','test') RETURNING id").fetchone()["id"]
        spid = c.execute("""INSERT INTO supplier_products(supplier_id,external_id,mpn,brand,name)
          VALUES (%s,'MATCH-001',%s,%s,%s) RETURNING id""", (sid,source["mpn"],source["brand"],source["name"])).fetchone()["id"]
    cross = run_matching()
    assert cross["processed"] == 1 and cross["auto_matched"] == 1, cross
    with connect() as c:
        decision = c.execute("SELECT status,confidence,method FROM product_match_decisions WHERE supplier_product_id=%s", (spid,)).fetchone()
        assert decision["status"] == "auto_matched" and float(decision["confidence"]) >= 0.98, decision
        linked = c.execute("SELECT master_product_id FROM supplier_products WHERE id=%s", (spid,)).fetchone()["master_product_id"]
        assert linked is not None
    assert run_matching()["processed"] == 0  # повторный запуск идемпотентен
    # Только название -> review; ручное подтверждение пишет отдельное решение и событие.
    with connect() as c:
        canonical = c.execute("SELECT id,canonical_name FROM master_products ORDER BY id LIMIT 1").fetchone()
        review_sid = c.execute("INSERT INTO suppliers(code,name,adapter_code,environment) VALUES ('reviewtest','Review Test','reviewtest','test') RETURNING id").fetchone()["id"]
        review_pid = c.execute("""INSERT INTO supplier_products(supplier_id,external_id,localized_name)
          VALUES (%s,'REVIEW-001',%s) RETURNING id""", (review_sid,canonical["canonical_name"])).fetchone()["id"]
        duplicate_pid = c.execute("""INSERT INTO supplier_products(supplier_id,external_id,localized_name)
          VALUES (%s,'REVIEW-002',%s) RETURNING id""", (review_sid,canonical["canonical_name"])).fetchone()["id"]
    review_result = run_matching()
    assert review_result["processed"] == 2 and review_result["review"] == 2, review_result
    set_manual_match(review_pid, canonical["id"], actor="integration-test")
    try:
        set_manual_match(duplicate_pid, canonical["id"], actor="integration-test")
    except ValueError:
        pass
    else:
        raise AssertionError("Повторная карточка одного поставщика не должна привязываться к тому же master")
    with connect() as c:
        manual = c.execute("SELECT status,decided_by FROM product_match_decisions WHERE supplier_product_id=%s", (review_pid,)).fetchone()
        assert manual["status"] == "manual" and manual["decided_by"] == "integration-test", manual
    # Иерархическое ценообразование и история. Сначала проверяем global rule,
    # затем защиту RRC и поведение при устаревшей закупочной цене.
    with connect() as c:
        c.execute("INSERT INTO pricing_rules(name,scope_type,scope_key,markup_percent,rounding_mode,rounding_step) VALUES ('Тестовая глобальная наценка','global','*',10,'ceil',10)")
        target_row = c.execute("""SELECT mp.id master_id,o.id offer_id,p.amount procurement_price FROM master_products mp
          JOIN supplier_products sp ON sp.master_product_id=mp.id
          JOIN supplier_offers o ON o.supplier_product_id=sp.id
          JOIN supplier_offer_prices p ON p.offer_id=o.id AND p.price_type='order' AND p.currency='RUB'
          JOIN suppliers s ON s.id=sp.supplier_id
          WHERE s.code='ocs' AND o.must_keep_rrc=FALSE AND o.available_for_order=TRUE
          ORDER BY mp.id LIMIT 1""").fetchone()
        target=target_row["master_id"]
        # Добавляем второе предложение с более низкой закупочной ценой:
        # проверяем реальное межпоставщицкое ранжирование, а не только один оффер.
        price_supplier = c.execute("INSERT INTO suppliers(code,name,adapter_code,environment,reliability_score) VALUES ('price-test','Price Test','price-test','test',0.9) RETURNING id").fetchone()["id"]
        price_product = c.execute("INSERT INTO supplier_products(supplier_id,master_product_id,external_id,brand,name) VALUES (%s,%s,'PRICE-001','TestBrand','Price test product') RETURNING id",(price_supplier,target)).fetchone()["id"]
        c.execute("""INSERT INTO product_match_decisions(supplier_product_id,master_product_id,status,confidence,method,algorithm_version,explanation)
          VALUES (%s,%s,'manual',1,'integration_manual','0.5.0','Integration test offer')""",(price_product,target))
        price_offer = c.execute("""INSERT INTO supplier_offers(supplier_product_id,shipment_city,available_for_order,min_order_quantity,multiplicity,must_keep_rrc)
          VALUES (%s,'Москва',TRUE,1,1,FALSE) RETURNING id""",(price_product,)).fetchone()["id"]
        c.execute("INSERT INTO supplier_offer_prices(offer_id,price_type,amount,currency) VALUES (%s,'order',%s,'RUB')",(price_offer,target_row["procurement_price"]*Decimal("0.9")))
        c.execute("INSERT INTO supplier_offer_stocks(offer_id,location_id,quantity,can_reserve) VALUES (%s,'TEST-WH',10,TRUE)",(price_offer,))
        rrc_target = c.execute("""SELECT mp.id master_id FROM master_products mp
          JOIN supplier_products sp ON sp.master_product_id=mp.id
          JOIN supplier_offers o ON o.supplier_product_id=sp.id
          JOIN suppliers s ON s.id=sp.supplier_id
          WHERE s.code='ocs' AND o.must_keep_rrc=TRUE AND o.available_for_order=TRUE
          ORDER BY mp.id LIMIT 1""").fetchone()["master_id"]
    priced = run_pricing(master_product_ids=[target,rrc_target],currency='RUB')
    assert priced["calculated"] == 2, priced
    with connect() as c:
        current = c.execute("""SELECT pp.retail_price,pp.status,pp.selected_offer_id,s.code supplier_code
          FROM master_product_prices pp JOIN suppliers s ON s.id=pp.selected_supplier_id
          WHERE pp.master_product_id=%s AND pp.currency='RUB'""",(target,)).fetchone()
        assert current and current["status"]=='active' and current["retail_price"]>0, current
        assert current["supplier_code"]=='price-test', current
        rrc = c.execute("""SELECT pp.retail_price,p.amount rrp FROM master_product_prices pp
          JOIN supplier_offers o ON o.id=pp.selected_offer_id
          JOIN supplier_offer_prices p ON p.offer_id=o.id AND p.price_type='end_user' AND p.currency='RUB'
          WHERE pp.master_product_id=%s AND pp.currency='RUB'""",(rrc_target,)).fetchone()
        assert rrc and rrc["retail_price"] >= rrc["rrp"], rrc
        old_price=current["retail_price"]
        c.execute("""UPDATE supplier_offer_prices SET observed_at=now()-interval '2 days'
          WHERE price_type IN ('order','price_list') AND offer_id IN
          (SELECT o.id FROM supplier_offers o JOIN supplier_products sp ON sp.id=o.supplier_product_id WHERE sp.master_product_id=%s)""",(target,))
    stale = run_pricing(master_product_ids=[target],currency='RUB')
    assert stale["needs_update"] == 1, stale
    with connect() as c:
        preserved=c.execute("SELECT retail_price,status FROM master_product_prices WHERE master_product_id=%s AND currency='RUB'",(target,)).fetchone()
        assert preserved["retail_price"]==old_price and preserved["status"]=='needs_update', preserved
        history=c.execute("SELECT count(*) n FROM master_product_price_history WHERE master_product_id=%s",(target,)).fetchone()["n"]
        assert history==1, history
    # Реестр поставщиков 0.6.1: создание, настройки подключения и расписания.
    registry_supplier = create_supplier(code="registry-test", name="Registry Test", adapter_code="test", environment="test")
    registry_id = registry_supplier["id"]
    connection = save_connection(registry_id, base_url="https://supplier.example/api", auth_type="bearer", secret_ref="env:REGISTRY_TEST_TOKEN", timeout_seconds=45)
    assert connection["secret_ref"] == "env:REGISTRY_TEST_TOKEN" and connection["timeout_seconds"] == 45
    schedule = save_sync_settings(registry_id, schedule_mode="INTERVAL", interval_minutes=360,
        timezone="Europe/Moscow", enabled=True, max_attempts=4)
    assert schedule["schedule_mode"] == "INTERVAL" and schedule["enabled"] is True
    loaded = get_supplier(registry_id)
    assert loaded["code"] == "registry-test" and loaded["interval_minutes"] == 360
    assert any(item["id"] == registry_id for item in list_suppliers())
    set_supplier_enabled(registry_id, False)
    loaded = get_supplier(registry_id)
    assert loaded["is_active"] is False and loaded["schedule_enabled"] is False
    try:
        save_sync_settings(registry_id, schedule_mode="INTERVAL", interval_minutes=60, enabled=True)
    except ValueError:
        pass
    else:
        raise AssertionError("Нельзя включить расписание отключённого поставщика")
    # Контракт ссылок на секреты (ADR-018): vault: не принимается ни реестром, ни схемой.
    try:
        save_connection(registry_id, base_url="https://supplier.example/api", auth_type="bearer", secret_ref="vault:prod/ocs")
    except ValueError:
        pass
    else:
        raise AssertionError("Реестр не должен принимать ссылку vault:")
    try:
        with connect() as c:
            c.execute("UPDATE supplier_connections SET secret_ref=%s WHERE supplier_id=%s", ("vault:prod/ocs", registry_id))
    except Exception:
        pass
    else:
        raise AssertionError("Схема не должна принимать ссылку vault:")
    print("OK: supplier registry, secret reference (без открытого секрета), interval schedule and disable safety")
    print("OK: secret reference contract — vault: отклоняется реестром и ограничением схемы")
    scheduler_supplier = create_supplier(code="scheduler-test", name="Scheduler Test", adapter_code="test", environment="test")
    scheduler_id = scheduler_supplier["id"]
    scheduled = save_sync_settings(scheduler_id, schedule_mode="INTERVAL", interval_minutes=30,
        timezone="UTC", enabled=True, max_attempts=4)
    with connect() as c:
        c.execute("UPDATE supplier_sync_settings SET next_run_at=now()-interval '2 hours' WHERE supplier_id=%s", (scheduler_id,))
    first_queue = enqueue_due_jobs()
    second_queue = enqueue_due_jobs()
    with connect() as c:
        jobs = c.execute("SELECT supplier_id,job_type,status,trigger_source,idempotency_key FROM sync_jobs WHERE supplier_id=%s", (scheduler_id,)).fetchall()
        settings_after = c.execute("SELECT next_run_at,last_scheduled_at FROM supplier_sync_settings WHERE supplier_id=%s", (scheduler_id,)).fetchone()
        heartbeat = c.execute("SELECT status FROM sync_scheduler_state WHERE component='scheduler'").fetchone()
    assert len(jobs) == 1 and jobs[0]["job_type"] == "FULL_SYNC" and jobs[0]["trigger_source"] == "schedule", jobs
    assert jobs[0]["idempotency_key"].startswith(f"schedule:{scheduler_id}:FULL_SYNC:"), jobs
    assert settings_after["next_run_at"] > __import__('datetime').datetime.now(__import__('datetime').timezone.utc), settings_after
    assert heartbeat and heartbeat["status"] == "running", heartbeat
    assert first_queue["queued"] >= 1 and second_queue["queued"] == 0, (first_queue, second_queue)
    print("OK: scheduler due-job enqueue, idempotency, next-run advancement and heartbeat")
    with connect() as c:
        ocs_supplier_id = c.execute("SELECT id FROM suppliers WHERE code='ocs'").fetchone()["id"]
    manual_job = enqueue_manual_job(ocs_supplier_id)
    assert manual_job["status"] == "pending", manual_job
    assert run_once(worker_id="integration-worker") is True
    with connect() as c:
        completed = c.execute("SELECT status,attempts,trigger_source FROM sync_jobs WHERE id=%s", (manual_job["id"],)).fetchone()
        linked_run = c.execute("SELECT status,is_complete,sync_job_id FROM supplier_sync_runs WHERE sync_job_id=%s", (manual_job["id"],)).fetchone()
    assert completed["status"] == "success" and completed["attempts"] == 1, completed
    assert linked_run and linked_run["status"] == "success" and linked_run["is_complete"] is True, linked_run
    print("OK: manual FULL_SYNC job, Worker claim/execute/complete and sync_run correlation")
    scenario("normal")
    print("OK: PostgreSQL migrations, OCS import 140/140, повторный импорт без дублей, demo SupplierAdapter, partial response safety")
    print("OK: 143 новых master products, cross-supplier MPN+brand auto-match, name-only review, manual confirm and same-supplier duplicate guard")
    print("OK: pricing hierarchy, best offer across suppliers, RRC floor, price history and stale price preservation")
    run_api_checks()
    run_file_price_checks()
    run_fx_cache_checks()
    run_commercial_integration_checks()
    print("COUNTS:", counts())
    print("ВСЕ POSTGRESQL ИНТЕГРАЦИОННЫЕ ТЕСТЫ ПРОЙДЕНЫ")
if __name__ == "__main__": main()
