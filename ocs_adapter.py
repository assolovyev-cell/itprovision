"""Преобразователь OCS B2B API в единый контракт ITProvision."""
from __future__ import annotations
from decimal import Decimal, InvalidOperation
import re

from availability import observation
from normalizer import CURRENCY_ALIASES, clean_text
from typing import Optional, Sequence
from ocs_client import OcsClient, OcsError
from supplier_contract import (CONTRACT_VERSION, SupplierCategory, SupplierContent,
    SupplierOffer, SupplierPrice, SupplierProduct, SupplierProperty, SupplierStock)

SUPPLIER_CODE = "ocs"

def _lower_dict(value):
    return {str(k).lower(): v for k, v in value.items()} if isinstance(value, dict) else {}

def _optional_text(value) -> Optional[str]:
    if value is None: return None
    value = str(value).strip()
    return value or None

def _decimal(value, field_name: str) -> Optional[Decimal]:
    if value is None or value == "": return None
    if isinstance(value, bool): raise OcsError(200, f"Некорректное числовое поле {field_name}")
    try: result = Decimal(str(value))
    except (InvalidOperation, ValueError): raise OcsError(200, f"Некорректное числовое поле {field_name}: {value!r}")
    if not result.is_finite() or result < 0:
        raise OcsError(200, f"Некорректное числовое поле {field_name}: {value!r}")
    return result

def _optional_bool(value, field_name: str) -> Optional[bool]:
    if value is None: return None
    if isinstance(value, bool): return value
    if value in (0, 1): return bool(value)
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "1", "yes", "да"): return True
        if value in ("false", "0", "no", "нет"): return False
    raise OcsError(200, f"Некорректное логическое поле {field_name}: {value!r}")

def _flatten_categories(nodes, parent=None, path=()):
    for node in nodes or ():
        row = _lower_dict(node)
        external_id, name = _optional_text(row.get("category")), _optional_text(row.get("name"))
        if not external_id or not name: raise OcsError(200, "OCS: категория без category или name")
        current_path = path + (name,)
        yield SupplierCategory(SUPPLIER_CODE, external_id, name, parent, current_path)
        yield from _flatten_categories(row.get("children") or (), external_id, current_path)

class OcsAdapter:
    """Адаптер преобразует данные; не пишет их в БД и не выбирает цену."""
    supplier_code = SUPPLIER_CODE
    contract_version = CONTRACT_VERSION
    def __init__(self, client: OcsClient): self.client = client

    def get_categories(self) -> tuple[SupplierCategory, ...]:
        return tuple(_flatten_categories(self.client.categories()))

    def get_offers(self, category_ids: Sequence[str], shipment_city: str, **options) -> tuple[SupplierOffer, ...]:
        if not shipment_city or not shipment_city.strip(): raise ValueError("Для получения предложений OCS требуется shipment_city")
        requested = {str(x) for x in category_ids}
        if not requested: raise ValueError("Список category_ids не должен быть пустым")
        records = self.client.products_by_categories(list(category_ids), shipment_city, **options)
        result, seen = [], set()
        for record in records:
            item = _lower_dict(record)
            pr = _lower_dict(item.get("product")); pack = _lower_dict(item.get("packageinformation")); price = _lower_dict(item.get("price"))
            external_id = _optional_text(pr.get("itemid")); category_id = _optional_text(pr.get("category"))
            if not external_id: raise OcsError(200, "OCS: товар без product.itemId")
            if external_id in seen: raise OcsError(200, f"OCS: повтор itemId={external_id} в одном пакете")
            if category_id not in requested: raise OcsError(200, f"OCS: товар {external_id} пришёл из незапрошенной категории {category_id}")
            seen.add(external_id)
            catalog_path = pr.get("catalogpath") or ()
            if not isinstance(catalog_path, (list, tuple)): raise OcsError(200, f"OCS: некорректный catalogPath у товара {external_id}")
            product = SupplierProduct(
                supplier_code=SUPPLIER_CODE, external_id=external_id,
                mpn=clean_text(pr.get("partnumber")) or None, brand=_optional_text(pr.get("producer")),
                name=_optional_text(pr.get("itemname")), localized_name=_optional_text(pr.get("itemnamerus")),
                product_name=_optional_text(pr.get("productname")), category_external_id=category_id,
                condition=_optional_text(pr.get("condition")), warranty=_optional_text(pr.get("warranty")),
                vat_percent=_decimal(pr.get("vatpercent"), "product.vatPercent"),
                country_code=_optional_text(pr.get("originalcountryisocode")),
                catalog_path=tuple(x for x in catalog_path if isinstance(x, dict)),
                weight_kg=_decimal(pack.get("weight"), "packageInformation.weight"),
                width_m=_decimal(pack.get("width"), "packageInformation.width"),
                height_m=_decimal(pack.get("height"), "packageInformation.height"),
                depth_m=_decimal(pack.get("depth"), "packageInformation.depth"),
                volume_m3=_decimal(pack.get("volume"), "packageInformation.volume"),
                units=_optional_text(pack.get("units")),
                gtin=_optional_text(pr.get("gtin") or pr.get("ean") or pr.get("upc")))
            prices = []
            for api_key, contract_key in (("order", "order"), ("pricelist", "price_list"), ("enduser", "end_user"), ("enduserweb", "end_user_web")):
                money = _lower_dict(price.get(api_key)); amount = _decimal(money.get("value"), f"price.{api_key}.value")
                currency = _optional_text(money.get("currency"))
                if amount is not None and not currency: raise OcsError(200, f"OCS: у цены {api_key} товара {external_id} отсутствует валюта")
                if currency:
                    value = currency.upper()
                    currency = CURRENCY_ALIASES.get(value, value)
                    if not re.fullmatch(r"[A-Z]{3}", currency):
                        raise OcsError(200, f"OCS: некорректный код валюты цены {api_key}")
                prices.append(SupplierPrice(contract_key, amount, currency))
            locations = item.get("locations") or ()
            if not isinstance(locations, (list, tuple)): raise OcsError(200, f"OCS: некорректный locations у товара {external_id}")
            stock, location_ids = [], set()
            for loc_raw in locations:
                loc = _lower_dict(loc_raw); qty = _lower_dict(loc.get("quantity"))
                location_id = _optional_text(loc.get("location"))
                if not location_id or location_id in location_ids:
                    raise OcsError(200, "OCS: отсутствующий или повторяющийся идентификатор склада")
                location_ids.add(location_id)
                quantity = _decimal(qty.get("value"), "locations.quantity.value")
                lower_bound = bool(_optional_bool(qty.get("isgreatthan"), "locations.quantity.isGreatThan"))
                reserve = _optional_bool(loc.get("canreserve"), "locations.canReserve")
                stock.append(SupplierStock(
                    location_id=location_id, location_type=_optional_text(loc.get("type")),
                    description=_optional_text(loc.get("description")), quantity=quantity,
                    quantity_is_lower_bound=lower_bound, can_reserve=reserve,
                    availability=observation(_optional_text(qty.get("value")), "warehouse", "ocs-v2",
                                             quantity=quantity, lower_bound=lower_bound, can_reserve=reserve),
                    departure_date=_optional_text(loc.get("departuredate")), arrival_date=_optional_text(loc.get("arrivaldate")),
                    delivery_date=_optional_text(loc.get("deliverydate"))))
            result.append(SupplierOffer(
                supplier_code=SUPPLIER_CODE, external_product_id=external_id, shipment_city=shipment_city,
                product=product, prices=tuple(prices), stock=tuple(stock),
                available_for_order=_optional_bool(item.get("isavailablefororder"), "isAvailableForOrder"),
                min_order_quantity=_decimal(pack.get("minorderquantity"), "packageInformation.minOrderQuantity"),
                multiplicity=_decimal(pack.get("multiplicity"), "packageInformation.multiplicity"),
                must_keep_rrc=_optional_bool(price.get("mustkeependuserprice"), "price.mustKeepEndUserPrice"),
                discount_b2b=_decimal(price.get("discountb2b"), "price.discountB2B")))
        return tuple(result)

    def get_content(self, external_product_ids: Sequence[str]) -> tuple[SupplierContent, ...]:
        if not external_product_ids: return ()
        requested, seen, result = {str(x) for x in external_product_ids}, set(), []
        for record in self.client.content(list(external_product_ids)):
            row = _lower_dict(record); external_id = _optional_text(row.get("itemid"))
            if not external_id: raise OcsError(200, "OCS content: запись без itemId")
            if external_id not in requested: raise OcsError(200, f"OCS content: неожиданный itemId={external_id}")
            if external_id in seen: raise OcsError(200, f"OCS content: повтор itemId={external_id}")
            seen.add(external_id); props = []
            for raw in row.get("properties") or ():
                prop = _lower_dict(raw); value = prop.get("value")
                props.append(SupplierProperty(_optional_text(prop.get("name")) or "", None if value is None else str(value).strip(),
                    _optional_text(prop.get("type")), _optional_text(prop.get("unit")), _optional_text(prop.get("description"))))
            images = row.get("images") or row.get("imageurls") or ()
            urls = tuple(x.strip() for x in images if isinstance(x, str) and x.strip())
            result.append(SupplierContent(SUPPLIER_CODE, external_id, tuple(props), urls))
        return tuple(result)
