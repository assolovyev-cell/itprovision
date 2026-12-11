#!/usr/bin/env python3
"""Изолированный mock OCS API. Только синтетические данные, без исходящих API-вызовов."""
import gzip
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HOST = os.getenv("MOCK_HOST", "0.0.0.0")
PORT = int(os.getenv("MOCK_PORT", "8099"))
TOKEN = os.getenv("MOCK_TOKEN", "test-token")
SCENARIO = os.getenv("MOCK_SCENARIO", "normal")
STATE_LOCK = threading.Lock()

CATEGORIES = [
    {"category": "IT", "name": "IT-оборудование", "children": [
        {"category": "LAP", "name": "Ноутбуки", "children": [
            {"category": "LAP-B", "name": "Ноутбуки бизнес", "children": []},
            {"category": "LAP-C", "name": "Ноутбуки корпоративные", "children": []}]},
        {"category": "PC", "name": "Компьютеры", "children": [
            {"category": "PC-S", "name": "Рабочие станции", "children": []}]},
        {"category": "CMP", "name": "Комплектующие", "children": [
            {"category": "CMP-M", "name": "Материнские платы", "children": []},
            {"category": "CMP-R", "name": "Оперативная память", "children": []}]},
        {"category": "NET", "name": "Сетевое оборудование", "children": [
            {"category": "NET-S", "name": "Коммутаторы", "children": []}]},
        {"category": "PER", "name": "Периферия", "children": [
            {"category": "PER-M", "name": "Мониторы", "children": []}]},
    ]}
]
LEAF_CATEGORIES = ["LAP-B", "LAP-C", "PC-S", "CMP-M", "CMP-R", "NET-S", "PER-M"]


def make_item(i, cat):
    types = {
        "LAP-B": ("Ноутбук Business", "Business laptop", "NB"),
        "LAP-C": ("Ноутбук Corporate", "Corporate laptop", "NC"),
        "PC-S": ("Рабочая станция", "Workstation", "WS"),
        "CMP-M": ("Материнская плата", "Motherboard", "MB"),
        "CMP-R": ("Оперативная память", "Memory module", "RAM"),
        "NET-S": ("Коммутатор", "Network switch", "SW"),
        "PER-M": ("Монитор", "Monitor", "MON"),
    }
    ru, en, prefix = types[cat]
    # Дублирующиеся/похожие названия и модели специально включены в набор.
    model_no = (i % 18) + 1
    part = f"{prefix}-{model_no:03d}"
    price = 18000 + (i * 1379) % 310000
    qty = [0, 1, 3, 8, 24][i % 5]
    if i % 29 == 0:
        qty = 0
    if i % 37 == 0:
        price = 0  # некорректная цена для проверки фильтров ITProvision
    if i % 41 == 0:
        qty = None  # неизвестный остаток
    item_id = 100000 + i
    return {
        "product": {"itemId": str(item_id), "partNumber": part, "producer": ["Lenovo", "Dell", "HP", "ASUS", "Acer"][i % 5],
                    "category": cat, "itemNameRus": f"{ru} {model_no}", "itemName": f"{en} {model_no}",
                    "productName": f"{part} {model_no}", "condition": "Regular", "warranty": str(12 + (i % 3) * 12),
                    "vatPercent": 20, "originalCountryISOCode": "CN",
                    "catalogPath": [{"category": "IT", "name": "IT-оборудование"}]},
        "isAvailableForOrder": i % 23 != 0,
        "packageInformation": {"weight": 2.4, "width": 0.35, "height": 0.08, "depth": 0.25,
                               "volume": 0.007, "minOrderQuantity": 1, "multiplicity": 1, "units": "шт"},
        "price": {"priceList": {"value": round(price / 90, 2), "currency": "USD"},
                  "order": {"value": price, "currency": "RUB"},
                  "endUser": {"value": round(price * 1.15, 2), "currency": "RUB"},
                  "endUserWeb": {"value": round(price * 1.12 / 90, 2), "currency": "USD"},
                  "mustKeepEndUserPrice": i % 17 == 0, "discountB2B": 0},
        "locations": ([{"location": "MSK", "description": "Тестовый склад Москва", "type": "ShipmentCity",
                        "quantity": {"value": qty, "isGreatThan": i % 13 == 0}, "canReserve": True}]
                      if qty is not None else [])
    }

DATA = {cat: [] for cat in LEAF_CATEGORIES}
for n in range(1, 141):
    category = LEAF_CATEGORIES[(n - 1) % len(LEAF_CATEGORIES)]
    DATA[category].append(make_item(n, category))

with STATE_LOCK:
    CURRENT_SCENARIO = SCENARIO
    REQUEST_COUNTS = {}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8") if obj is not None else b""
        compressed = "gzip" in self.headers.get("Accept-Encoding", "") and bool(body)
        if compressed:
            body = gzip.compress(body)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        if self.headers.get("X-API-Key") != TOKEN:
            self._send(401, {"message": "unauthorized"})
            return False
        return True

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size) if size else b"[]"
        return json.loads(raw.decode("utf-8"))

    def _scenario(self, path):
        global CURRENT_SCENARIO
        with STATE_LOCK:
            scenario = CURRENT_SCENARIO
            REQUEST_COUNTS[path] = REQUEST_COUNTS.get(path, 0) + 1
            count = REQUEST_COUNTS[path]
        if scenario == "http500":
            self._send(500, {"message": "synthetic server error"})
            return True
        if scenario == "http429_once" and count == 1:
            self._send(429, {"message": "synthetic rate limit"})
            return True
        if scenario == "unauthorized":
            self._send(401, {"message": "synthetic unauthorized"})
            return True
        return False

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            self._send(200, {"status": "ok", "scenario": CURRENT_SCENARIO, "products": sum(map(len, DATA.values()))})
            return
        if path == "/__mock/scenario":
            self._send(200, {"scenario": CURRENT_SCENARIO})
            return
        if path == "/__mock/state":
            with STATE_LOCK:
                state = {"scenario": CURRENT_SCENARIO, "request_counts": dict(REQUEST_COUNTS)}
            self._send(200, state)
            return
        if not self._auth():
            return
        if self._scenario(path):
            return
        if path == "/api/v2/catalog/categories":
            self._send(200, CATEGORIES)
        elif path == "/api/v2/logistic/shipment/cities":
            self._send(200, ["Москва"])
        elif path == "/api/v2/logistic/stocks/locations":
            self._send(200, [{"location": "MSK", "name": "Тестовый склад Москва", "reservationAvailable": True,
                              "type": "ShipmentCity"}])
        elif path == "/api/v2/account/currencies/exchanges":
            self._send(200, [{"currencyPair": "USD/RUB", "rate": 90.0}, {"currencyPair": "EUR/RUB", "rate": 98.5}])
        else:
            self._send(404, {"message": "not found"})

    def do_POST(self):
        global CURRENT_SCENARIO
        path = urlparse(self.path).path
        body = self._body()
        if path == "/__mock/scenario":
            scenario = body.get("scenario", "normal") if isinstance(body, dict) else "normal"
            allowed = {"normal", "empty", "partial", "http500", "http429_once", "unauthorized"}
            if scenario not in allowed:
                self._send(400, {"message": "unknown scenario", "allowed": sorted(allowed)})
                return
            with STATE_LOCK:
                CURRENT_SCENARIO = scenario
                REQUEST_COUNTS.clear()
            self._send(200, {"scenario": CURRENT_SCENARIO})
            return
        if not self._auth():
            return
        if self._scenario(path):
            return
        if path == "/api/v2/catalog/categories/batch/products":
            scenario = CURRENT_SCENARIO
            if scenario == "empty":
                self._send(200, {"result": [], "errors": []})
                return
            result = [item for cat in body for item in DATA.get(cat, [])]
            if scenario == "partial":
                result = result[:max(1, len(result) // 2)]
                self._send(200, {"result": result, "errors": [{"code": "SYNTHETIC_PARTIAL", "message": "deliberately incomplete test response"}]})
            else:
                self._send(200, {"result": result, "errors": []})
        elif path == "/api/v2/content/batch":
            result = [{"itemId": i, "partNumber": f"TEST-{i}", "properties": [
                {"name": "Диагональ", "type": "Number", "unit": "дюйм", "value": "24"},
                {"name": "Тестовая характеристика", "type": "String", "value": "synthetic"}]} for i in body]
            self._send(200, {"result": result, "errors": []})
        elif path == "/api/v2/catalog/products/batch":
            wanted = {str(x) for x in body}
            result = [it for rows in DATA.values() for it in rows if it["product"]["itemId"] in wanted]
            self._send(200, {"result": result, "errors": []})
        else:
            self._send(404, {"message": "not found"})

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    print(f"Mock OCS listening on {HOST}:{PORT}; scenario={CURRENT_SCENARIO}; synthetic items={sum(map(len, DATA.values()))}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
