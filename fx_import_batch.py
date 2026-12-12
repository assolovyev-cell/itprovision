"""Доверенный вход синтетического API для отдельного кандидата."""
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import json

from db import require_test_target
from fx_controls import exchange_decimal
from ocs_adapter import OcsAdapter


class _FetchedOCS:
    def __init__(self, body):
        self.payload = json.loads(body, parse_float=lambda value: value)
        if self.payload.get("complete") is not True:
            raise ValueError("incomplete FX batch")

    def categories(self):
        return self.payload["categories"]

    def products_by_categories(self, categories, city):
        if city != self.payload["city"]:
            raise ValueError("FX batch city mismatch")
        return self.payload["rows"]


class _PinnedSyntheticAdapter(OcsAdapter):
    """Переносит уже разобранные данные на идентичность допущенного fixture."""
    def __init__(self, source):
        super().__init__(source)
        self.supplier_code = source.payload.get("supplier_code", "ocs")
        self.adapter_code = "ocs"

    def get_categories(self):
        return tuple(replace(row,supplier_code=self.supplier_code) for row in super().get_categories())

    def get_offers(self, category_ids, city):
        return tuple(replace(row,supplier_code=self.supplier_code,
                             product=replace(row.product,supplier_code=self.supplier_code))
                     for row in super().get_offers(category_ids,city))


def import_pinned_api_batch(fetch, city, *, batch_connection=None):
    """fetch возвращает исходные байты ответа. Допуск digest проверяется в БД."""
    from importer import _import_supplier

    require_test_target()
    payload = fetch()
    if not isinstance(payload, bytes):
        raise ValueError("FX batch must be received as bytes")
    source = _FetchedOCS(payload)
    adapter = _PinnedSyntheticAdapter(source)
    adapter.observed_at = datetime.fromisoformat(source.payload["observed_at"])
    return _import_supplier(adapter, city, fx_batch=sha256(payload).hexdigest(), batch_connection=batch_connection)


def begin_batch(conn, digest, supplier_id, city, observed_at):
    current = conn.execute("""SELECT 1 FROM fx.fx_batch_sources
      WHERE digest=%s AND supplier_id=%s AND city=%s AND observed_at=%s AND accepted""",
      (digest, supplier_id, city, observed_at)).fetchone()
    if current is None:
        raise ValueError("FX batch source not admitted")
    if conn.execute("SELECT 1 FROM fx.fx_batch_imports WHERE digest=%s", (digest,)).fetchone():
        return True
    conn.execute("SELECT set_config('itprovision.batch_digest',%s,true)", (digest,))
    return False


def finish_batch(conn, digest, run_id, rows):
    from db import jsonb

    conn.execute("SELECT fx.record_price_batch(%s,%s,%s::jsonb)", (digest, run_id, jsonb(rows)))


def raw_price_text(amount):
    return format(exchange_decimal(amount), "f")
