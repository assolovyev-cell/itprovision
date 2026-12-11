"""Клиент OCS B2B API (connector.b2b.ocs.ru).

Только стандартная библиотека Python 3.8+ — ничего ставить на Raspberry Pi не нужно.
Что делает:
  * передаёт токен в заголовке X-API-Key;
  * держит лимит запросов в час (счётчик хранится в файле, переживает перезапуск);
  * повторяет запрос при 429 / 5xx / сетевых сбоях с нарастающей паузой;
  * понятно объясняет 401/403 (токен или IP не в белом списке).
"""
import gzip
import json
import logging
import os
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("ocs")


class OcsError(Exception):
    def __init__(self, status, message, body=""):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.body = body


class RateLimiter:
    """Скользящее окно: не более max_per_hour запросов за последние 3600 с."""

    def __init__(self, max_per_hour, state_file=None):
        self.max = max_per_hour
        self.state_file = state_file
        self.stamps = []
        if state_file and os.path.exists(state_file):
            try:
                with open(state_file, encoding="utf-8") as f:
                    self.stamps = [float(x) for x in json.load(f)]
            except (OSError, ValueError):
                self.stamps = []

    def _purge(self):
        limit = time.time() - 3600
        self.stamps = [t for t in self.stamps if t > limit]

    def _save(self):
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.stamps, f)
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def wait(self):
        self._purge()
        while len(self.stamps) >= self.max:
            pause = self.stamps[0] + 3600 - time.time() + 1
            log.warning("Достигнут лимит %s запросов/час, жду %.0f с", self.max, pause)
            time.sleep(max(pause, 1))
            self._purge()
        self.stamps.append(time.time())
        self._save()


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    return str(v)


def _unwrap(data, what):
    """Проверяет полноту ответа каталога/контента; неполный ответ не считается пустым."""
    if data is None:
        raise OcsError(200, f"{what}: API вернул пустое тело ответа")
    if isinstance(data, dict):
        low = {k.lower(): v for k, v in data.items()}
        errors = low.get("errors")
        if errors:
            detail = json.dumps(errors, ensure_ascii=False)[:1000]
            raise OcsError(200, f"{what}: API вернул частичный ответ с ошибками: {detail}")
        if "result" not in low or not isinstance(low["result"], list):
            raise OcsError(200, f"{what}: отсутствует корректный массив result")
        return low["result"]
    if isinstance(data, list):
        return data
    raise OcsError(200, f"{what}: неожиданный формат ответа API")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OcsClient:
    def __init__(self, api_key, base_url="https://connector.b2b.ocs.ru",
                 max_per_hour=200, state_file=None, timeout=120, retries=4,
                 retry_base_seconds=30, verify_tls=True, deadline=None):
        if not api_key:
            raise ValueError("Не задан OCS_API_KEY")
        from config_guard import environment, assert_supplier_ready
        self.production = environment() == "production"
        assert_supplier_ready(base_url, api_key, verify_tls)
        self.key = api_key
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        # Бюджет времени одной попытки задания: абсолютный момент (time.monotonic),
        # после которого запросы к поставщику не отправляются. None — лимита нет.
        self.deadline = deadline
        self.retries = max(0, int(retries))
        self.retry_base_seconds = max(0.0, float(retry_base_seconds))
        self.verify_tls = bool(verify_tls)
        self.ssl_context = None if self.verify_tls else ssl._create_unverified_context()
        self.limiter = RateLimiter(max_per_hour, state_file)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context())) if self.production else None

    # ---------- низкий уровень ----------
    def _request(self, method, path, params=None, body=None):
        url = self.base + path
        if params:
            q = {k: _fmt(v) for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"accept": "application/json", "X-API-Key": self.key, "Accept-Encoding": "gzip"}
        if data is not None:
            headers["Content-Type"] = "application/json"

        for attempt in range(self.retries + 1):
            self.limiter.wait()
            request_timeout = self.timeout
            if self.deadline is not None:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    raise OcsError(408, "превышен лимит времени задания: бюджет попытки исчерпан")
                request_timeout = min(request_timeout, max(remaining, 0.1))
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            retry_after = None
            try:
                response = self.opener.open(req, timeout=request_timeout) if self.production else urllib.request.urlopen(req, timeout=request_timeout, context=self.ssl_context)
                with response as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw.decode("utf-8")) if raw.strip() else None
            except urllib.error.HTTPError as e:
                raw = e.read() or b""
                try:
                    if e.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                except OSError:
                    pass
                text = raw.decode("utf-8", "replace")[:500]
                if e.code == 404:
                    raise OcsError(404, "endpoint не найден; проверьте URL и версию API", text)
                if e.code in (401, 403):
                    raise OcsError(e.code, "доступ запрещён: проверьте API-ключ, права доступа "
                                           "и разрешённый для подключения IP-адрес", text)
                if e.code == 429 or e.code >= 500:
                    ra = e.headers.get("Retry-After")
                    retry_after = float(ra) if ra and ra.isdigit() else None
                    err = OcsError(e.code, "лимит запросов" if e.code == 429 else "ошибка сервера", text)
                else:
                    raise OcsError(e.code, "некорректный запрос", text)
            except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
                err = OcsError(0, "сетевая ошибка")

            if attempt == self.retries:
                raise err
            pause = retry_after if retry_after is not None else min(
                self.retry_base_seconds * 2 ** attempt, 600)
            log.warning("Ошибка OCS status=%s; повтор через %.0f с (%d/%d)",
                        err.status, pause, attempt + 1, self.retries)
            time.sleep(pause)

    # ---------- справочники ----------
    def categories(self):
        """Дерево категорий: [{category, name, children: [...]}]."""
        return self._request("GET", "/api/v2/catalog/categories") or []

    def shipment_cities(self):
        return self._request("GET", "/api/v2/logistic/shipment/cities") or []

    def locations(self, shipment_city):
        return self._request("GET", "/api/v2/logistic/stocks/locations",
                             {"shipmentcity": shipment_city}) or []

    def currencies(self):
        return self._request("GET", "/api/v2/account/currencies/exchanges") or []

    # ---------- каталог: цены и остатки ----------
    def products_by_categories(self, categories, shipment_city, **flags):
        """POST /catalog/categories/batch/products — список кодов категорий в теле запроса."""
        params = {"shipmentcity": shipment_city, **flags}
        data = self._request("POST", "/api/v2/catalog/categories/batch/products",
                             params, list(categories))
        return _unwrap(data, "catalog/categories")

    def products_by_ids(self, item_ids, shipment_city, **flags):
        """POST /catalog/products/batch — список itemId в теле запроса."""
        params = {"shipmentcity": shipment_city, **flags}
        data = self._request("POST", "/api/v2/catalog/products/batch", params, list(item_ids))
        return _unwrap(data, "catalog/products")

    # ---------- контент: характеристики ----------
    def content(self, item_ids):
        """POST /content/batch — характеристики (properties) и картинки."""
        data = self._request("POST", "/api/v2/content/batch", None, list(item_ids))
        return _unwrap(data, "content")

    def content_changes(self, date_from):
        """GET /content/changes?from=... Формат даты в документации не уточнён
        (пример '02/05/2021'); по умолчанию синхронизация этот метод не использует."""
        return self._request("GET", "/api/v2/content/changes", {"from": date_from}) or []
