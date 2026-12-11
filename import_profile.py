"""Declarative import profile. Selectors contain literal columns or XML paths."""
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from availability import validate_dictionary

MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 30_000
XML_PATH = re.compile(r"(?:[\w:-]+/)*(?:@[\w:-]+|[\w:-]+|#text)")


class ProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class SourceValue(ProfileModel):
    field: str | None = Field(default=None, min_length=1, max_length=160)
    column: int | None = Field(default=None, ge=1, le=128)
    literal: str | None = Field(default=None, max_length=500)
    root: bool = False
    required: bool = False

    @model_validator(mode="after")
    def check_source(self):
        if sum(value is not None for value in (self.field, self.column, self.literal)) != 1 or self.root and self.field is None:
            raise ValueError("Укажите field, column или literal")
        return self


class PriceMapping(ProfileModel):
    amount: SourceValue
    currency: SourceValue | None = None
    rate: SourceValue | None = None
    vat_included: SourceValue | None = None


class StockMapping(ProfileModel):
    value: SourceValue
    location: SourceValue
    kind: Literal["warehouse", "reserved", "transit"] = "warehouse"
    collection: str | None = Field(default=None, max_length=160)
    symbols: dict[str, list[str | None]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_symbols(self):
        validate_dictionary(self.symbols, self.kind)
        return self


class CategoryMapping(ProfileModel):
    collection: str = Field(max_length=160)
    id: SourceValue
    name: SourceValue
    parent: SourceValue | None = None


class RateMapping(ProfileModel):
    collection: str = Field(max_length=160)
    currency: SourceValue
    rate: SourceValue


class ImportProfile(ProfileModel):
    version: str = Field(pattern=r"^[A-Za-z0-9._-]{1,40}$")
    file_name: str = Field(min_length=1, max_length=200)
    format: Literal["xls", "xlsx", "csv", "xml", "yml"]
    encoding: Literal["utf-8", "utf-8-sig", "cp1251", "cp866", "utf-16"] = "utf-8-sig"
    delimiter: Literal[",", ";", "\t", "|"] = ";"
    decimal_separator: Literal[".", ","] | None = None
    quotechar: Literal['"', "'"] = '"'
    sheet: str | None = Field(default=None, max_length=100)
    header_row: int = Field(default=1, ge=1, le=MAX_ROWS)
    data_start: int | None = Field(default=None, ge=1, le=MAX_ROWS)
    rows: str | None = Field(default=None, max_length=160)
    root_tag: str | None = Field(default=None, max_length=80)
    expected_count: int | None = Field(default=None, gt=0, le=MAX_ROWS)
    snapshot: bool = False
    fields: dict[Literal["id", "name", "mpn", "brand", "gtin", "category", "unit", "vat_percent",
                         "vat_included", "orderable", "min_order_quantity", "multiplicity"], SourceValue]
    prices: dict[Literal["order", "price_list", "end_user", "end_user_web", "sale"], PriceMapping] = Field(default_factory=dict)
    stocks: list[StockMapping] = Field(default_factory=list, max_length=32)
    properties: dict[str, SourceValue] = Field(default_factory=dict, max_length=64)
    unit_map: dict[str, str] = Field(default_factory=dict, max_length=32)
    categories: CategoryMapping | None = None
    rates: RateMapping | None = None
    category_separator: str = Field(default="/", min_length=1, max_length=5)

    @model_validator(mode="after")
    def check_profile(self):
        file = Path(self.file_name)
        suffixes = {"xml", "yml", "yaml"} if self.format == "yml" else {self.format}
        if (file.name != self.file_name or "\\" in self.file_name or ":" in self.file_name
                or any(ord(char) < 32 for char in self.file_name)
                or file.suffix.lower().lstrip(".") not in suffixes):
            raise ValueError("Ожидается имя файла подходящего формата без пути")
        if any(self.fields.get(key) is None or self.fields[key].field is None and self.fields[key].column is None for key in ("id", "name")):
            raise ValueError("Обязательны колонки id и name")
        if self.snapshot and self.expected_count is None:
            raise ValueError("Полный снимок требует expected_count")
        mappings = [*self.fields.values(), *self.properties.values()]
        mappings.extend(source for price in self.prices.values()
                        for source in (price.amount, price.currency, price.rate, price.vat_included) if source)
        mappings.extend(source for stock in self.stocks for source in (stock.location, stock.value))
        if self.format in {"xml", "yml"}:
            if self.categories:
                mappings.extend(source for source in (self.categories.id, self.categories.name, self.categories.parent) if source)
            if self.rates:
                mappings.extend((self.rates.currency, self.rates.rate))
            if any(mapping.column is not None or mapping.field is not None and not XML_PATH.fullmatch(mapping.field)
                   for mapping in mappings):
                raise ValueError("Для XML/YML используйте простой путь к элементу или атрибуту")
            if not self.rows or not self.root_tag or self.format == "yml" and self.root_tag != "yml_catalog":
                raise ValueError("Для XML/YML требуются root_tag и rows")
            for path in [self.rows, *(s.collection for s in self.stocks if s.collection),
                         *(group.collection for group in (self.categories, self.rates) if group)]:
                if not XML_PATH.fullmatch(path) or "@" in path or "#" in path:
                    raise ValueError("Некорректный путь коллекции XML")
        elif self.rows or self.root_tag or self.categories or self.rates or any(s.collection for s in self.stocks):
            raise ValueError("Коллекции доступны только для XML/YML")
        if self.format not in {"xml", "yml"} and any(mapping.root for mapping in mappings):
            raise ValueError("Корневой селектор доступен только для XML/YML")
        if self.data_start is not None and self.data_start <= self.header_row:
            raise ValueError("data_start должен следовать после header_row")
        if any(unit not in {"шт", "м", "бухта", "упак"} for unit in self.unit_map.values()):
            raise ValueError("Недопустимая целевая единица измерения")
        return self
