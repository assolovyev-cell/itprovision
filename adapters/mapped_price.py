"""Preview and import the same declarative price mapping without guessing tax or FX."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path
import re
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from adapters.file_categories import selected_file_categories
from availability import interpret_availability
from import_file_reader import InputError, MAX_CELL, read_source, xml_value
from import_profile import ImportProfile, MAX_BYTES, MAX_ROWS
from normalizer import CURRENCY_ALIASES, clean_text, normalize_sku, parse_decimal, parse_money
from supplier_contract import SupplierCategory, SupplierContent, SupplierOffer, SupplierPrice, SupplierProduct, SupplierProperty, SupplierStock
from supplier_validation import validate_supplier_code

UNITS = {"шт": "шт", "шт.": "шт", "штука": "шт", "м": "м", "м.": "м", "метр": "м",
         "бухта": "бухта", "упак": "упак", "упак.": "упак", "упаковка": "упак"}
MAX_ISSUES = 1000


class FieldError(ValueError):
    def __init__(self, field, raw, reason):
        super().__init__(reason)
        self.field, self.raw, self.reason = field, raw, reason


@dataclass
class Batch:
    categories: dict = field(default_factory=dict)
    offers: dict = field(default_factory=dict)
    content: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    issue_count: int = 0
    rows: int = 0

    def issue(self, row, field, raw, reason, column=None):
        self.issue_count += 1
        if len(self.issues) < MAX_ISSUES:
            self.issues.append({"row": row, "field": field, "raw": raw[:500] if isinstance(raw, str) else raw,
                                "reason": reason, "column": column})


def read_value(mapping, row, root):
    if mapping is None:
        return None
    if mapping.literal is not None:
        return mapping.literal
    value = (xml_value(root if mapping.root else row, mapping.field)
             if root is not None else row.get(mapping.field or mapping.column))
    if value is not None and (len(value) > MAX_CELL or "\0" in value):
        raise FieldError(mapping.field, None, "invalid_field_text")
    if mapping.required and not clean_text(value):
        raise FieldError(mapping.field or mapping.column, value, "missing_required")
    return value


def mapped_decimal(raw, separator):
    if separator is None:
        return parse_decimal(raw)
    text = clean_text(raw)
    parts = text.split(separator)
    if len(parts) > 2 or len(parts) == 2 and not re.fullmatch(r"[0-9]+", parts[1]):
        return None
    other = "." if separator == "," else ","
    integer = parts[0]
    grouped = rf"[+-]?[0-9]{{1,3}}(?:{re.escape(other)}[0-9]{{3}})+"
    if re.fullmatch(grouped, integer):
        integer = integer.replace(other, "")
    elif re.fullmatch(r"[+-]?[0-9]{1,3}( [0-9]{3})+", integer):
        integer = integer.replace(" ", "")
    elif not re.fullmatch(r"[+-]?[0-9]+", integer):
        return None
    return Decimal(integer + ("." + parts[1] if len(parts) == 2 else ""))


def boolean(value, field):
    token = clean_text(value).casefold()
    if not token:
        return None
    if token in {"true", "1", "yes", "да"}:
        return True
    if token in {"false", "0", "no", "нет"}:
        return False
    raise FieldError(field, value, "invalid_boolean")


def currency_code(value, field):
    token = clean_text(value).upper()
    code = CURRENCY_ALIASES.get(token, token)
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise FieldError(field, value, "invalid_currency")
    return code


def checked_number(number, value, field, *, scale=6, max_value=Decimal(10 ** 14)):
    if number is None or number < 0 or number >= max_value or number != round(number, scale):
        raise FieldError(field, value, "invalid_number_or_precision")
    return number


def category_tree(root, profile, supplier):
    mapping = profile.categories
    if mapping is None:
        return {}
    rows = root.findall(mapping.collection)
    if len(rows) > MAX_ROWS:
        raise InputError("category_limit")
    records, result = {}, {}
    for row in rows:
        key = clean_text(read_value(mapping.id, row, root))
        label = clean_text(read_value(mapping.name, row, root))
        parent = clean_text(read_value(mapping.parent, row, root)) or None
        if not key or not label or key in records:
            raise InputError("invalid_category")
        records[key] = (label, parent)
    def visit(key, ancestors):
        if key in result:
            return result[key]
        if key not in records or key in ancestors or len(ancestors) >= 32:
            raise InputError("invalid_category_tree")
        label, parent = records[key]
        path = (visit(parent, ancestors | {key}).path if parent else ()) + (label,)
        result[key] = SupplierCategory(supplier, key, label, parent, path)
        return result[key]
    for key in records:
        visit(key, set())
    return result


def source_rates(root, profile):
    mapping = profile.rates
    if mapping is None:
        return {}
    rows = root.findall(mapping.collection)
    if len(rows) > 128:
        raise InputError("rate_limit")
    rates = {}
    for row in rows:
        code = currency_code(read_value(mapping.currency, row, root), "rates.currency")
        raw = read_value(mapping.rate, row, root)
        rate = mapped_decimal(raw, profile.decimal_separator)
        if code in rates or rate is None or rate <= 0:
            raise FieldError("rates.rate", raw, "invalid_or_duplicate_rate")
        rates[code] = {"raw": raw, "value": str(rate)}
    return rates


def map_offer(row, root, profile, supplier, city, categories, rates):
    number = partial(mapped_decimal, separator=profile.decimal_separator)
    raw = {name: read_value(mapping, row, root) for name, mapping in profile.fields.items()}
    text = {name: clean_text(value) for name, value in raw.items()}
    key = normalize_sku(text["id"])
    if not key or len(key) > 200:
        raise FieldError("id", raw["id"], "invalid_id")
    if not text["name"]:
        raise FieldError("name", raw["name"], "missing_required")
    category = text.get("category") or "Прочее"
    additions = {}
    if profile.categories:
        if category not in categories:
            raise FieldError("category", raw.get("category"), "unknown_category")
    else:
        parent = None
        path = tuple(part.strip() for part in category.split(profile.category_separator) if part.strip())
        if not path or len(path) > 32:
            raise FieldError("category", raw.get("category"), "invalid_category_path")
        for index, label in enumerate(path, 1):
            category = sha256(repr(path[:index]).encode()).hexdigest()[:24]
            additions[category] = SupplierCategory(supplier, category, label, parent, path[:index])
            parent = category
    unit_raw = text.get("unit", "").casefold()
    unit = profile.unit_map.get(unit_raw, UNITS.get(unit_raw))
    if unit_raw and unit is None:
        raise FieldError("unit", raw["unit"], "unknown_unit")
    vat = None
    if text.get("vat_percent"):
        vat = checked_number(number(text["vat_percent"].removesuffix("%")), raw["vat_percent"],
                             "vat_percent", scale=3, max_value=Decimal(101))
        if vat > 100:
            raise FieldError("vat_percent", raw["vat_percent"], "invalid_vat")
    period = {}
    for field in ("min_order_quantity", "multiplicity"):
        if text.get(field):
            period[field] = checked_number(number(text[field]), raw[field], field,
                                           max_value=Decimal(10 ** 12))
            if period[field] == 0:
                raise FieldError(field, raw[field], "invalid_order_quantity")
    included = boolean(raw.get("vat_included"), "vat_included")
    orderable = boolean(raw.get("orderable"), "orderable")
    product = SupplierProduct(supplier, key, text.get("mpn") or None, text.get("brand") or None,
                              text["name"], text["name"], text["name"], category, gtin=text.get("gtin") or None,
                              units=unit, vat_percent=vat)
    prices, amounts = [], {}
    for price_type, mapping in profile.prices.items():
        value = read_value(mapping.amount, row, root)
        if not clean_text(value):
            continue
        parsed = parse_money(value, number_parser=number)
        amount = checked_number(parsed[0] if parsed else None, value, f"prices.{price_type}.amount")
        raw_code = read_value(mapping.currency, row, root)
        code = currency_code(raw_code or parsed[1], f"prices.{price_type}.currency")
        if parsed[1] and parsed[1] != code:
            raise FieldError(f"prices.{price_type}.currency", raw_code, "currency_conflict")
        rate = read_value(mapping.rate, row, root)
        rate_evidence = rates.get(code)
        if clean_text(rate):
            parsed_rate = number(rate)
            if parsed_rate is None or parsed_rate <= 0:
                raise FieldError(f"prices.{price_type}.rate", rate, "invalid_rate")
            rate_evidence = {"raw": rate, "value": str(parsed_rate)}
        price_vat = boolean(read_value(mapping.vat_included, row, root), f"prices.{price_type}.vat_included")
        prices.append(SupplierPrice(price_type, amount, code))
        amounts[price_type] = {"raw": value, "source_amount": str(amount), "currency": code, "raw_currency": raw_code,
                               "rate": rate_evidence, "vat_included": included if price_vat is None else price_vat}
    stocks = {}
    for mapping in profile.stocks:
        nodes = row.findall(mapping.collection) if mapping.collection else (row,)
        if mapping.collection and not nodes:
            raise FieldError("stocks", None, "warehouse_collection_missing")
        if len(nodes) > 64 or len(stocks) + len(nodes) > 128:
            raise FieldError("stocks", None, "warehouse_limit")
        for node in nodes:
            value = read_value(mapping.value, node, root)
            location = clean_text(read_value(mapping.location, node, root))
            if not location or len(location) > 200 or location in stocks:
                raise FieldError("stocks.location", location, "invalid_or_duplicate_location")
            signal = interpret_availability(value, mapping.kind, profile.version, mapping.symbols, number_parser=number)
            if signal.quantity is not None:
                checked_number(signal.quantity, value, f"stocks.{location}")
            elif clean_text(value) and signal.status == "unknown" and clean_text(value).casefold() not in mapping.symbols:
                raise FieldError(f"stocks.{location}", value, "unmapped_stock")
            stocks[location] = SupplierStock(location, mapping.kind, None, signal.quantity,
                quantity_is_lower_bound=signal.quantity_kind == "lower_bound",
                can_reserve=signal.status == "available", availability=signal)
    properties = tuple(SupplierProperty(name, value) for name, mapping in profile.properties.items()
                       if (value := read_value(mapping, row, root)) is not None and value.strip())
    offer = SupplierOffer(supplier, key, city, product, tuple(prices), tuple(stocks.values()), orderable, **period)
    return offer, SupplierContent(supplier, key, properties), additions, {
        "profile_version": profile.version, "raw_id": raw["id"], "raw_unit": raw.get("unit"),
        "vat_included": included, "raw_vat_percent": raw.get("vat_percent"), "prices": amounts}


def preview(raw, profile, supplier, city):
    batch = Batch()
    seen = {}
    try:
        root, rows = read_source(raw, profile)
        batch.categories = category_tree(root, profile, supplier)
        rates = source_rates(root, profile)
        for number, row, malformed in rows:
            batch.rows += 1
            if malformed is not None:
                batch.issue(number, "row", malformed, "field_count_mismatch")
                continue
            try:
                raw_key = read_value(profile.fields["id"], row, root)
                key = normalize_sku(raw_key)
                if key:
                    if key in seen:
                        previous, original = seen[key]
                        if previous is not None:
                            batch.issue(previous, "id", original, "duplicate_id")
                            seen[key] = (None, original)
                        batch.issue(number, "id", raw_key, "duplicate_id")
                        for target in (batch.offers, batch.content, batch.evidence):
                            target.pop(key, None)
                        continue
                    seen[key] = number, raw_key
                offer, content, additions, evidence = map_offer(row, root, profile, supplier, city,
                                                                 batch.categories, rates)
                batch.categories.update(additions)
                batch.offers[key], batch.content[key], batch.evidence[key] = offer, content, evidence
            except FieldError as exc:
                batch.issue(number, exc.field, exc.raw, exc.reason)
            except InputError as exc:
                batch.issue(number, "row", None, str(exc))
    except FieldError as exc:
        batch.issue(None, exc.field, exc.raw, exc.reason)
    except InputError as exc:
        batch.issue(exc.row, "file", None, str(exc), exc.column)
    except (ValueError, KeyError, OSError, BadZipFile, ParseError):
        batch.issue(None, "file", None, "unreadable_file")
    except Exception as exc:
        # xlrd and openpyxl use independent exception classes for rejected containers.
        if type(exc).__module__.split(".")[0] not in {"xlrd", "openpyxl"}:
            raise
        batch.issue(None, "file", None, "unreadable_workbook")
    if profile.expected_count is not None and batch.rows != profile.expected_count:
        batch.issue(None, "expected_count", str(batch.rows), "row_count_mismatch")
    if not batch.offers:
        batch.issue(None, "file", None, "no_valid_offers")
    return batch


def preview_report(batch):
    return {"rows": batch.rows, "valid_offers": len(batch.offers), "can_import": batch.issue_count == 0,
            "issue_count": batch.issue_count, "reported_issues": batch.issues, "preview": [
                {"id": offer.external_product_id, "name": offer.product.name, "unit": offer.product.units,
                 "prices": [asdict(price) for price in offer.prices],
                 "stocks": [asdict(stock.availability) for stock in offer.stock]}
                for offer in list(batch.offers.values())[:20]]}


class MappedPriceAdapter:
    adapter_code = "file_price"
    contract_version = "1.0"

    def __init__(self, supplier, profile, folder, city):
        self.supplier_code = validate_supplier_code(supplier)
        self.profile = ImportProfile.model_validate(profile)
        self.profile_code = self.profile.version
        self.full_snapshot = self.profile.snapshot
        self.source_filename = self.profile.file_name
        self.path = Path(folder) / self.source_filename
        self.city = city
        self.batch = None

    def _checked_batch(self):
        if self.batch is None:
            if self.path.is_symlink() or not self.path.is_file():
                raise InputError("invalid_source_file")
            before = self.path.stat()
            with self.path.open("rb") as source:
                raw = source.read(MAX_BYTES + 1)
            after = self.path.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                raise InputError("source_changed")
            batch = preview(raw, self.profile, self.supplier_code, self.city)
            if batch.issue_count:
                raise InputError("preview_rejected")
            self.batch = batch
            self.source_sha256 = sha256(raw).hexdigest()
            self.observed_at = datetime.fromtimestamp(before.st_mtime, timezone.utc)
        return self.batch

    def get_categories(self):
        return tuple(self._checked_batch().categories.values())

    def get_offers(self, category_ids, shipment_city, **options):
        if shipment_city != self.city:
            raise ValueError("shipment_city mismatch")
        batch = self._checked_batch()
        allowed = selected_file_categories(batch.categories.values(), category_ids)
        offers = tuple(offer for offer in batch.offers.values()
                       if allowed is None or offer.product.category_external_id in allowed)
        if self.full_snapshot and len(offers) != len(batch.offers):
            raise InputError("partial_category_selection_for_snapshot")
        return offers

    def get_content(self, external_product_ids):
        return tuple(self._checked_batch().content[key] for key in external_product_ids)

    def source_evidence(self, external_product_id):
        evidence = self._checked_batch().evidence[external_product_id]
        return evidence | {"snapshot_sha256": self.source_sha256, "observed_at": self.observed_at.isoformat()}
