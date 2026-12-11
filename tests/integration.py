#!/usr/bin/env python3
"""Интеграционные тесты OCS-коннектора против изолированного mock API."""
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env.test"
DB = ROOT / "data" / "ocs.sqlite"
BASE = os.environ.get("OCS_BASE_URL", "http://mock-ocs:8099")


def request(path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=5) as response:
        raw = response.read()
        return json.loads(raw.decode()) if raw else {}


def set_scenario(name):
    request("/__mock/scenario", {"scenario": name})


def mock_state():
    return request("/__mock/state")


def run_sync(command, expect_ok=True):
    env = os.environ.copy()
    # These settings are deliberately short and apply only to the synthetic test.
    env["OCS_RETRIES"] = "2"
    env["OCS_RETRY_BASE_SECONDS"] = "0.01"
    env["OCS_BASE_URL"] = BASE
    p = subprocess.run(
        [sys.executable, str(ROOT / "sync.py"), command, "--force", "--env", str(ENV_FILE)],
        cwd=ROOT, env=env, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, timeout=60
    )
    if expect_ok and p.returncode != 0:
        raise AssertionError(f"Команда {command} завершилась с ошибкой:\n{p.stdout}")
    if not expect_ok and p.returncode == 0:
        raise AssertionError(f"Команда {command} неожиданно завершилась успешно:\n{p.stdout}")
    return p.stdout


def counts():
    with sqlite3.connect(DB) as db:
        return {
            "products": db.execute("SELECT COUNT(*) FROM products").fetchone()[0],
            "prices": db.execute("SELECT COUNT(*) FROM prices").fetchone()[0],
            "stock": db.execute("SELECT COUNT(*) FROM stock").fetchone()[0],
            "categories_fresh": db.execute(
                "SELECT COUNT(*) FROM categories WHERE products_synced_at IS NOT NULL"
            ).fetchone()[0],
        }


def data_snapshot():
    """Снимок содержимого и freshness: сравниваем данные, а не только количество строк."""
    with sqlite3.connect(DB) as db:
        return {
            "products": db.execute("SELECT * FROM products ORDER BY item_id").fetchall(),
            "prices": db.execute("SELECT * FROM prices ORDER BY item_id, shipment_city").fetchall(),
            "stock": db.execute(
                "SELECT * FROM stock ORDER BY item_id, shipment_city, location"
            ).fetchall(),
            "categories": db.execute(
                "SELECT code, products_synced_at FROM categories ORDER BY code"
            ).fetchall(),
        }


def assert_export():
    index_path = ROOT / "export" / "index.json"
    assert index_path.is_file(), "Не создан export/index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert len(index["categories"]) == 7, index
    exported = []
    for category in index["categories"]:
        path = ROOT / "export" / category["file"]
        assert path.is_file(), f"Нет файла категории: {path}"
        rows = json.loads(path.read_text(encoding="utf-8"))
        assert len(rows) == category["count"]
        exported.extend(rows)
    assert len(exported) == 140, len(exported)

    forbidden = {"order_value", "order_cur", "list_value", "list_cur",
                 "rrc_value", "ric_value", "purchase_price", " закупочная цена"}
    for item in exported:
        assert not (forbidden & set(item)), item
        # В тестовой конфигурации публичный прайс выбирается только из endUser*
        assert item["priceType"] in (None, "endUserWeb", "endUser"), item
        assert item["price"] is None or isinstance(item["price"], (int, float))
        assert "mustKeepRrc" in item
    return exported


def main():
    # Проверяем независимый контракт и преобразователь до запуска интеграционных сценариев.
    unit = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(ROOT / "tests"), "-p", "test_*.py", "-v"],
        cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30
    )
    if unit.returncode != 0:
        raise AssertionError("Модульные тесты адаптера не пройдены:\n" + unit.stdout)
    print("OK: единый контракт SupplierAdapter и преобразователь OCS — модульные тесты пройдены")
    for _ in range(30):
        try:
            request("/health")
            break
        except Exception:
            time.sleep(1)
    else:
        raise SystemExit("Mock OCS не отвечает")

    # 1. Полная синхронизация и проверка фактических значений.
    set_scenario("normal")
    run_sync("all")
    baseline = counts()
    assert baseline == {
        "products": 140, "prices": 140, "stock": 137, "categories_fresh": 7
    }, baseline
    exported = assert_export()
    with sqlite3.connect(DB) as db:
        row = db.execute(
            "SELECT order_value, rrc_value, ric_value FROM prices "
            "WHERE item_id='100001' AND shipment_city='Москва'"
        ).fetchone()
        stock = db.execute(
            "SELECT qty FROM stock WHERE item_id='100001' AND shipment_city='Москва'"
        ).fetchone()
    assert row is not None and row[0] == 19379 and row[1] == 22285.85, row
    assert row[2] is not None and row[2] > 0, row
    assert stock == (1,), stock
    print("OK: нормальная синхронизация, 140 товаров, 140 цен, 137 строк остатков, 7 категорий")
    print("OK: проверены реальные значения цены/остатка и структура публичного JSON")

    stable = data_snapshot()

    # 2. Пустой и частичный ответ не должны менять каталог или freshness.
    for scenario in ("empty", "partial"):
        set_scenario(scenario)
        output = run_sync("products", expect_ok=False)
        after = data_snapshot()
        assert after == stable, {
            "scenario": scenario, "data_changed": after != stable,
            "counts": counts(), "output": output
        }
        print(f"OK: {scenario} — содержимое БД и метки свежести не изменились")

    # 3. HTTP 401: немедленный отказ, без повторных попыток, без изменения БД.
    set_scenario("unauthorized")
    output = run_sync("products", expect_ok=False)
    state = mock_state()
    unauthorized_count = state["request_counts"].get("/api/v2/catalog/categories", 0)
    assert unauthorized_count == 1, {
        "expected_requests": 1, "actual": unauthorized_count, "state": state
    }
    assert "HTTP 401" in output, output
    assert data_snapshot() == stable, "HTTP 401 изменил данные или freshness в БД"
    print("OK: HTTP 401 — один запрос, без retry; данные и freshness сохранены")

    # 4. HTTP 429: первая попытка отклоняется, повторная проходит.
    set_scenario("http429_once")
    run_sync("products")
    state = mock_state()
    count_429 = state["request_counts"].get("/api/v2/catalog/categories", 0)
    assert count_429 == 2, {"expected_requests": 2, "actual": count_429, "state": state}
    after_429 = counts()
    assert after_429["products"] == 140 and after_429["prices"] == 140, after_429
    print("OK: HTTP 429 — повторный запрос выполнен, синхронизация завершилась успешно")

    # Снова фиксируем состояние после успешной синхронизации, затем проверяем 500.
    stable_after_429 = data_snapshot()
    set_scenario("http500")
    output = run_sync("products", expect_ok=False)
    state = mock_state()
    count_500 = state["request_counts"].get("/api/v2/catalog/categories", 0)
    assert count_500 == 3, {"expected_requests": 3, "actual": count_500, "state": state}
    assert "HTTP 500" in output, output
    assert data_snapshot() == stable_after_429, "HTTP 500 изменил данные или freshness в БД"
    print("OK: HTTP 500 — выполнены 3 попытки (2 повтора), данные и freshness сохранены")

    # 5. HTTP 404 не должен превращаться в пустой список/успешный ответ.
    set_scenario("normal")
    sys.path.insert(0, str(ROOT))
    from ocs_client import OcsClient, OcsError
    client = OcsClient("test-token", BASE, max_per_hour=10000, retries=0)
    try:
        client._request("GET", "/endpoint-that-does-not-exist")
    except OcsError as exc:
        assert exc.status == 404
        print("OK: HTTP 404 возвращается как OcsError")
    else:
        raise AssertionError("HTTP 404 не был распознан как ошибка")

    print("\nВСЕ ИНТЕГРАЦИОННЫЕ ТЕСТЫ ПРОЙДЕНЫ")
    print("Проверено: normal, empty, partial, HTTP 401, HTTP 429, HTTP 500, HTTP 404, экспорт и freshness.")


if __name__ == "__main__":
    main()
