"""Единый внутренний контракт поставщиков ITProvision.

Контракт не зависит от HTTP-клиента, БД или конкретного поставщика.
Денежные и количественные значения представлены Decimal.
"""
from __future__ import annotations
from dataclasses import dataclass
from availability import Availability
from decimal import Decimal
from typing import Optional, Protocol, Sequence, runtime_checkable

CONTRACT_VERSION = "1.0"

@dataclass(frozen=True)
class SupplierCategory:
    supplier_code: str
    external_id: str
    name: str
    parent_external_id: Optional[str] = None
    path: tuple[str, ...] = ()

@dataclass(frozen=True)
class SupplierProduct:
    supplier_code: str
    external_id: str
    mpn: Optional[str]
    brand: Optional[str]
    name: Optional[str]
    localized_name: Optional[str]
    product_name: Optional[str]
    category_external_id: Optional[str]
    condition: Optional[str] = None
    warranty: Optional[str] = None
    vat_percent: Optional[Decimal] = None
    country_code: Optional[str] = None
    catalog_path: tuple[dict, ...] = ()
    weight_kg: Optional[Decimal] = None
    width_m: Optional[Decimal] = None
    height_m: Optional[Decimal] = None
    depth_m: Optional[Decimal] = None
    volume_m3: Optional[Decimal] = None
    units: Optional[str] = None
    gtin: Optional[str] = None

@dataclass(frozen=True)
class SupplierPrice:
    price_type: str
    amount: Optional[Decimal]
    currency: Optional[str]

@dataclass(frozen=True)
class SupplierStock:
    location_id: Optional[str]
    location_type: Optional[str]
    description: Optional[str]
    quantity: Optional[Decimal]
    quantity_is_lower_bound: bool = False
    can_reserve: Optional[bool] = None
    departure_date: Optional[str] = None
    arrival_date: Optional[str] = None
    delivery_date: Optional[str] = None
    availability: Optional[Availability] = None

@dataclass(frozen=True)
class SupplierOffer:
    supplier_code: str
    external_product_id: str
    shipment_city: str
    product: SupplierProduct
    prices: tuple[SupplierPrice, ...]
    stock: tuple[SupplierStock, ...]
    available_for_order: Optional[bool]
    min_order_quantity: Optional[Decimal] = None
    multiplicity: Optional[Decimal] = None
    must_keep_rrc: Optional[bool] = None
    discount_b2b: Optional[Decimal] = None

@dataclass(frozen=True)
class SupplierProperty:
    name: str
    value: Optional[str]
    value_type: Optional[str] = None
    unit: Optional[str] = None
    description: Optional[str] = None

@dataclass(frozen=True)
class SupplierContent:
    supplier_code: str
    external_product_id: str
    properties: tuple[SupplierProperty, ...] = ()
    image_urls: tuple[str, ...] = ()

@runtime_checkable
class SupplierAdapter(Protocol):
    """Интерфейс, который реализует каждый адаптер поставщика."""
    supplier_code: str
    contract_version: str
    def get_categories(self) -> Sequence[SupplierCategory]: ...
    def get_offers(self, category_ids: Sequence[str], shipment_city: str, **options) -> Sequence[SupplierOffer]: ...
    def get_content(self, external_product_ids: Sequence[str]) -> Sequence[SupplierContent]: ...
