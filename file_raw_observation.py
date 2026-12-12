"""Диагностические исходные наблюдения файловых прайсов.

Не запись в БД, не SupplierPrice, не допуск источника. Сумма и курс сохраняются
как прочитанный текст и Decimal отдельно; рабочий адаптер остаётся неизменным.
"""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from hashlib import sha256
import json
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

from adapters.mapped_price import (
    FieldError, checked_number, currency_code, mapped_decimal, read_value, source_rates,
)
from fx_controls import calculation_rate, exchange_decimal
from import_file_reader import InputError, TypedRow, read_source
from import_profile import ImportProfile
from normalizer import clean_text, normalize_sku, parse_money


@dataclass(frozen=True)
class RawField:
    raw: str | None
    origin: str
    selector: str | None
    column: int | None = None


@dataclass(frozen=True)
class RawIssue:
    row: int | None
    field: str
    reason: str
    raw: str | None = None


@dataclass(frozen=True)
class RawPriceObservation:
    row: int
    identifier: RawField
    normalized_id: str
    price_type: str
    amount_field: RawField
    amount: Decimal | None
    amount_domain_valid: bool
    legacy_amount_compatible: bool
    currency_field: RawField
    currency: str | None
    rate_field: RawField
    original_rate: Decimal | None
    rate_domain_valid: bool
    diagnostic_calculation_rate: Decimal | None
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class RawFileReport:
    file_sha256: str
    profile_sha256: str
    profile_version: str
    format: str
    supplier: str
    city: str
    rows: int
    expected_count: int | None
    observations: tuple[RawPriceObservation, ...]
    issues: tuple[RawIssue, ...]
    duplicate_ids: tuple[str, ...]


def _raw_field(mapping, row, root):
    if mapping is None:
        return RawField(None, "NOT_MAPPED", None)
    value = read_value(mapping, row, root)
    if mapping.literal is not None:
        return RawField(value, "PROFILE_LITERAL", "literal")
    if root is not None:
        return RawField(value, "XML_TEXT", ("root:" if mapping.root else "row:") + mapping.field)
    key = mapping.field or mapping.column
    origin = row.cell_kinds.get(key, "MISSING") if isinstance(row, TypedRow) else "UNKNOWN_READBACK"
    column = row.column_numbers.get(key) if isinstance(row, TypedRow) else None
    return RawField(value, origin, f"field:{mapping.field}" if mapping.field else f"column:{mapping.column}", column)


def _parsed_money(raw, separator):
    if not clean_text(raw):
        return None, "missing_amount"
    if separator is None:
        # Legacy эвристика не устанавливает однозначную исходную величину.
        candidates = [parse_money(raw, number_parser=partial(mapped_decimal, separator=sep))
                      for sep in (".", ",")]
        if all(value is not None for value in candidates) and candidates[0] != candidates[1]:
            return None, "amount_decimal_separator_unconfirmed"
    result = parse_money(raw, number_parser=partial(mapped_decimal, separator=separator))
    return (result, None) if result is not None else (None, "invalid_amount")


def _parsed_rate(raw, separator):
    if not clean_text(raw):
        return None, "missing_rate"
    if separator is None:
        dot, comma = (mapped_decimal(raw, sep) for sep in (".", ","))
        if dot is not None and comma is not None and dot != comma:
            return None, "rate_decimal_separator_unconfirmed"
    value = mapped_decimal(raw, separator)
    return (value, None) if value is not None else (None, "invalid_rate")


def _domain_valid(value):
    try:
        exchange_decimal(value)
    except (ValueError, ArithmeticError):
        return False
    return True


def _legacy_compatible(value, raw):
    try:
        checked_number(value, raw, "amount")
    except (ValueError, ArithmeticError):
        return False
    return True


def _origin_reasons(field, prefix):
    if field.origin == "WORKBOOK_NUMERIC_READBACK":
        return (prefix + "_numeric_readback",)
    if field.origin in ("WORKBOOK_OTHER_READBACK", "UNKNOWN_READBACK"):
        return (prefix + "_nontext_readback",)
    if field.origin == "PROFILE_LITERAL":
        return (prefix + "_profile_literal",)
    return ()


def _collection_rate(profile, rates, code):
    if code not in rates:
        return RawField(None, "NOT_MAPPED", None)
    source = profile.rates.rate
    return RawField(rates[code]["raw"],
                    "PROFILE_LITERAL" if source.literal is not None else "XML_RATE_COLLECTION",
                    f"{profile.rates.collection}:{code}:{source.field or 'literal'}")


def _observe(number, identifier, key, price_type, mapping, row, root, profile, rates):
    reasons = list(_origin_reasons(identifier, "id"))
    if not key:
        reasons.append("missing_id")
    amount_field = _raw_field(mapping.amount, row, root)
    currency_field = _raw_field(mapping.currency, row, root)
    rate_field = _raw_field(mapping.rate, row, root)
    reasons.extend(_origin_reasons(amount_field, "amount"))
    reasons.extend(_origin_reasons(currency_field, "currency"))
    parsed, error = _parsed_money(amount_field.raw, profile.decimal_separator)
    if error:
        reasons.append(error)
    amount, inline = parsed if parsed is not None else (None, None)
    domain_valid = _domain_valid(amount)
    if amount is not None and not domain_valid:
        reasons.append("amount_outside_fx_domain")
    legacy = _legacy_compatible(amount, amount_field.raw)
    if amount is not None and not legacy:
        reasons.append("legacy_amount_incompatible")
    code = None
    try:
        raw_code = clean_text(currency_field.raw)
        code = currency_code(raw_code or inline, "currency")
        if inline and inline != code:
            reasons.append("currency_conflict")
            code = None
    except FieldError:
        reasons.append("missing_currency" if not clean_text(currency_field.raw) and not inline else "invalid_currency")
    if not clean_text(rate_field.raw) and code is not None and code in rates:
        rate_field = _collection_rate(profile, rates, code)
    reasons.extend(_origin_reasons(rate_field, "rate"))
    original_rate, rate_error = _parsed_rate(rate_field.raw, profile.decimal_separator)
    if rate_error and (rate_error != "missing_rate" or code != "RUB"):
        reasons.append(rate_error)
    valid_rate = _domain_valid(original_rate)
    calculated_rate = None
    if original_rate is not None:
        if not valid_rate:
            reasons.append("rate_outside_fx_domain")
        elif rate_field.origin not in ("WORKBOOK_NUMERIC_READBACK", "WORKBOOK_OTHER_READBACK", "UNKNOWN_READBACK"):
            try:
                # Только диагностический расчёт; никаких новых финансовых правил.
                calculated_rate = calculation_rate(original_rate)
            except (ValueError, ArithmeticError):
                reasons.append("invalid_calculation_rate")
    return RawPriceObservation(number, identifier, key, price_type, amount_field, amount,
                               domain_valid, legacy, currency_field, code, rate_field,
                               original_rate, valid_rate, calculated_rate,
                               tuple(dict.fromkeys(reasons)))


def extract_raw_observations(raw: bytes, profile: ImportProfile, *, supplier: str, city: str):
    """Исходные значения в памяти, включая несовместимые с legacy.

    supplier/city — метаданные вызывающей стороны; digest файла/профиля не
    подтверждает происхождение. XML row — порядковый номер элемента. Типы
    Excel означают readback из библиотеки в data_only режиме, не исходную
    точность до создания файла. Отчёт не имеет операции import/save.
    """
    profile = ImportProfile.model_validate(profile)
    profile_bytes = json.dumps(profile.model_dump(mode="json"), ensure_ascii=False,
                               sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    observations, issues = [], []
    ids = Counter()
    count = 0
    try:
        root, rows = read_source(raw, profile, include_cell_types=True)
        try:
            rates = source_rates(root, profile)
        except (FieldError, InputError) as exc:
            rates = {}
            issues.append(RawIssue(None, getattr(exc, "field", "rates"),
                                   getattr(exc, "reason", str(exc)), getattr(exc, "raw", None)))
        for number, row, malformed in rows:
            count += 1
            if malformed is not None:
                issues.append(RawIssue(number, "row", "field_count_mismatch"))
                continue
            try:
                identifier = _raw_field(profile.fields["id"], row, root)
            except (FieldError, InputError) as exc:
                issues.append(RawIssue(number, "id", getattr(exc, "reason", str(exc)),
                                       getattr(exc, "raw", None)))
                continue
            key = normalize_sku(identifier.raw)
            if key:
                ids[key] += 1
            for price_type, mapping in profile.prices.items():
                try:
                    observations.append(_observe(number, identifier, key, price_type, mapping,
                                                 row, root, profile, rates))
                except (FieldError, InputError) as exc:
                    issues.append(RawIssue(number, getattr(exc, "field", price_type),
                                           getattr(exc, "reason", str(exc)), getattr(exc, "raw", None)))
    except InputError as exc:
        issues.append(RawIssue(exc.row, "file", str(exc)))
    except (ValueError, KeyError, OSError, BadZipFile, ParseError):
        issues.append(RawIssue(None, "file", "unreadable_file"))
    except Exception as exc:
        if type(exc).__module__.split(".")[0] not in {"xlrd", "openpyxl"}:
            raise
        issues.append(RawIssue(None, "file", "unreadable_workbook"))
    if profile.expected_count is not None and count != profile.expected_count:
        issues.append(RawIssue(None, "expected_count", "row_count_mismatch", str(count)))
    duplicates = tuple(sorted(key for key, quantity in ids.items() if quantity > 1))
    for key in duplicates:
        issues.append(RawIssue(None, "id", "duplicate_id", key))
    return RawFileReport(sha256(raw).hexdigest(), sha256(profile_bytes).hexdigest(), profile.version,
                         profile.format, supplier, city, count, profile.expected_count,
                         tuple(observations), tuple(issues), duplicates)
