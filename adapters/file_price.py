"""Адаптер поставщика «прайс-файл» (релиз 0.7.0, ADR-020).

Адаптер реализует тот же контракт `SupplierAdapter`, что и HTTP-адаптер OCS,
поэтому файловый поставщик проходит через тот же конвейер: очередь → Worker →
импорт → сопоставление → расчёт цен.

Цены приводятся к рублям по курсу поставщика (ручной курс или доверенный сайт).
Цена, для которой курс недоступен, пропускается с записью в журнал разбора.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from decimal import Decimal
from typing import Optional

from availability import validate_profile
from currency_rates import RateError, RateProvider
from normalizer import NormalizationReport
from price_sources import get_source
from supplier_contract import (CONTRACT_VERSION, SupplierCategory, SupplierContent,
                               SupplierOffer, SupplierPrice, SupplierProduct, SupplierProperty,
                               SupplierStock)


def _category_id(path: tuple) -> str:
    digest = hashlib.sha1(" / ".join(path).encode("utf-8")).hexdigest()[:10]
    return f"CAT-{digest}"


class FilePriceAdapter:
    """Поставщик, чьи цены и остатки лежат в файле Excel в каталоге прайсов."""

    contract_version = CONTRACT_VERSION
    adapter_code = "file_price"

    def __init__(self, *, profile: str, config: Optional[dict] = None,
                 report: Optional[NormalizationReport] = None,
                 rate_provider: Optional[RateProvider] = None):
        self.config = dict(config or {})
        self.profile_code = str(profile or self.config.get("profile") or "").strip().lower()
        self.price_dir = str(self.config.get("price_dir") or "/data/prices")
        self.shipment_city = str(self.config.get("shipment_city") or "Москва")
        self.report = report or NormalizationReport(source=self.profile_code)
        self.source = get_source(self.profile_code, price_dir=self.price_dir)
        overrides = self.config.get("availability_profile")
        if overrides is not None:
            validate_profile(self.profile_code, overrides)
            self.source.availability_config = overrides
        self.supplier_code = self.source.profile.supplier_code
        self.supplier_name = self.source.profile.supplier_name
        self.rate_provider = rate_provider or RateProvider(
            manual=self.config.get("rates"),
            source=str(self.config.get("rate_source") or "manual"),
            as_of=self.config.get("rate_as_of"),
            json_path=self.config.get("rates_file"),
            allow_network=bool(self.config.get("allow_network", True)))
        self._records = None
        self._file_name = ""
        self.observed_at = None
        self._file_sha256 = None
        self._price_evidence = {}

    # --- данные источника ---
    def records(self):
        if self._records is None:
            path = self.source.find_file()
            self._file_name = path.name
            before = path.stat()
            digest = self._digest(path)
            records = self.source.records(self.report, path=path)
            after = path.stat()
            identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns")
            if any(getattr(before, field) != getattr(after, field) for field in identity) or digest != self._digest(path):
                raise ValueError("Прайс изменился во время чтения")
            self.observed_at = datetime.fromtimestamp(before.st_mtime, timezone.utc)
            self._file_sha256 = digest
            self._records = records
        return self._records

    @property
    def full_snapshot(self):
        # A skipped data row can hide an existing offer. Known header records
        # and empty price fields on retained offers do not imply missing offers.
        return not any(issue["reason"] in {"no_sku", "no_model", "rate_unavailable"}
                       for issue in self.report.skipped)

    def file_digest(self) -> str:
        """SHA-256 файла прайса — чтобы журнал разбора знал, какой файл читался."""
        self.records()
        return self._file_sha256

    @staticmethod
    def _digest(path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    # --- контракт ---
    def get_categories(self) -> tuple:
        categories: dict = {}
        for record in self.records():
            path = tuple(part for part in record.category_path if part)
            if not path:
                path = ("Прочее",)
            for depth in range(1, len(path) + 1):
                partial = path[:depth]
                identifier = _category_id(partial)
                parent = _category_id(partial[:-1]) if depth > 1 else None
                categories.setdefault(identifier, SupplierCategory(
                    self.supplier_code, identifier, partial[-1], parent, partial))
        return tuple(categories[key] for key in sorted(categories))

    def get_offers(self, category_ids, shipment_city, **options) -> tuple:
        city = str(shipment_city or self.shipment_city)
        categories = {category.external_id: category for category in self.get_categories()}
        requested = set(category_ids or ())
        # Files can assign products directly to ancestors of requested leaves.
        allowed = requested | {
            _category_id(category.path[:depth])
            for key, category in categories.items() if key in requested
            for depth in range(1, len(category.path))
        }
        offers: list = []
        for record in self.records():
            path = tuple(part for part in record.category_path if part) or ("Прочее",)
            category_id = _category_id(path)
            if allowed and category_id not in allowed:
                continue
            category = categories.get(category_id)
            prices: list = []
            price_evidence = self._price_evidence[record.external_id] = {}
            for price_type, amount, currency in record.prices:
                if amount is None:
                    continue
                entry = price_evidence[price_type] = {"source_amount": str(amount), "currency": currency}
                if str(currency).upper() == "RUB":
                    prices.append(SupplierPrice(price_type, amount, "RUB"))
                    continue
                try:
                    converted, rate = self.rate_provider.to_rub(amount, currency)
                except RateError as exc:
                    self.report.skip(record.row_number, "rate_unavailable",
                                     f"{currency}: {exc}")
                    continue
                entry["legacy_applied_rate"] = {"rate": str(rate.rate), "source": rate.source, "as_of": rate.as_of}
                self.report.count("price_converted")
                prices.append(SupplierPrice(price_type, converted, "RUB"))
            stocks: list = []
            stock_details = {key: (description, arrival) for key, _, description, arrival in record.stocks}
            for location_id, signal in record.stock_evidence:
                description, arrival = stock_details.get(location_id, (None, None))
                stocks.append(SupplierStock(location_id, signal.location_type, description,
                                           signal.quantity,
                                           quantity_is_lower_bound=signal.quantity_kind == "lower_bound",
                                           can_reserve=signal.status == "available",
                                           arrival_date=arrival, availability=signal))
            product = SupplierProduct(
                self.supplier_code, record.external_id, record.mpn, record.brand,
                record.name, record.name, record.name,
                category.external_id if category else None,
                warranty=record.warranty,
                units="шт",
                weight_kg=record.weight_kg, volume_m3=record.volume_m3,
                catalog_path=())
            offers.append(SupplierOffer(
                self.supplier_code, record.external_id, city, product,
                tuple(prices), tuple(stocks),
                {"in_stock": True, "unknown": None}.get(record.availability, False),
                Decimal("1"), Decimal("1"), record.must_keep_rrc))
        return tuple(offers)

    def legacy_price_observation(self, external_product_id):
        return self._price_evidence[external_product_id]

    def get_content(self, external_product_ids) -> tuple:
        wanted = set(external_product_ids or ())
        result: list = []
        for record in self.records():
            if wanted and record.external_id not in wanted:
                continue
            properties = tuple(
                SupplierProperty(name=name, value=value, value_type="text")
                for name, value in record.properties)
            result.append(SupplierContent(self.supplier_code, record.external_id, properties))
        return tuple(result)