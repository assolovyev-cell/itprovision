"""Профили файловых источников цены (релиз 0.7.0, ADR-020).

Каждый профиль описывает один формат прайс-файла: где искать файл, как устроена
шапка, какая колонка что значит и как из строки получается товарное предложение.
Добавление нового прайса — это новый профиль, а не правка конвейера.

Профили:

* `3logic`      — прайс 3Logic: разделы, артикул, Partnumber, цена $ и рубли, наличие;
* `softtroni`   — склад-прайс SoftTroni: шапка в четыре строки, валютные цены,
                 остатки по восьми складам (Москва, удалённые, Новосибирск, Красноярск,
                 Омск, Владивосток, Барнаул);
* `h3c`         — наличие H3C: код товара, наименование, количество, аналоги;
* `servers_stock` — матрица наличия серверов по складу и транзиту.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Optional

from availability import normalize_availability, observation
from normalizer import (clean_text, normalize_sku, parse_decimal,
                        parse_date, parse_int, parse_money, sku_key, title_key)
from xlsx_reader import read_table


@dataclass(frozen=True)
class SourceRecord:
    """Нормализованная товарная строка источника."""

    external_id: str
    name: Optional[str] = None
    mpn: Optional[str] = None
    brand: Optional[str] = None
    category_path: tuple = ()
    properties: tuple = ()
    prices: tuple = ()
    stocks: tuple = ()
    availability: str = "unknown"
    must_keep_rrc: bool = False
    city: str = "Москва"
    row_number: int = 0
    weight_kg: Optional[Decimal] = None
    volume_m3: Optional[Decimal] = None
    warranty: Optional[str] = None
    stock_evidence: tuple = ()


@dataclass(frozen=True)
class Warehouse:
    """Склад или направление поставки с указанием колонок файла."""

    id: str
    label: str
    on_hand: Optional[int] = None
    reserve: Optional[int] = None
    free: Optional[int] = None
    transit_qty: Optional[int] = None
    transit_eta: Optional[int] = None


@dataclass(frozen=True)
class PriceSourceProfile:
    """Описание формата прайс-файла."""

    code: str
    supplier_code: str
    supplier_name: str
    file_patterns: tuple
    file_format: str
    sheet: Optional[str] = None
    header_row: int = 0
    data_start: Optional[int] = None
    columns: dict = field(default_factory=dict)
    warehouses: tuple = ()
    price_types: dict = field(default_factory=dict)
    default_currency: str = "RUB"
    convert_to_rub: bool = True
    aggregation: str = "row"
    notes: tuple = ()


class FilePriceSource:
    """Базовый класс источника: поиск файла, чтение таблицы, разбор колонок."""

    profile: PriceSourceProfile

    def __init__(self, profile: PriceSourceProfile, *, price_dir: str):
        self.profile = profile
        self.price_dir = Path(price_dir)
        self.availability_config = None

    # --- поиск файла ---
    def find_file(self) -> Path:
        """Самый свежий файл, подходящий под шаблоны профиля."""
        candidates: list = []
        for pattern in self.profile.file_patterns:
            candidates.extend(self.price_dir.glob(pattern))
        candidates = [path for path in candidates if path.is_file()]
        if not candidates:
            raise FileNotFoundError(
                f"{self.profile.supplier_code}: не найден прайс-файл в {self.price_dir} "
                f"по шаблонам {', '.join(self.profile.file_patterns)}")
        candidates.sort(key=lambda path: (path.stat().st_mtime, path.name))
        return candidates[-1]

    # --- чтение ---
    def read_table(self, path=None) -> tuple:
        path = path if path is not None else self.find_file()
        header, rows = read_table(path, sheet=self.profile.sheet,
                                 header_row=self.profile.header_row,
                                 data_start=self.profile.data_start)
        return header, rows, path

    def resolve(self, header: list, name: str) -> Optional[int]:
        """Индекс колонки: по имени в шапке или напрямую (профиль задаёт индекс)."""
        spec = self.profile.columns.get(name)
        if spec is None:
            return None
        if isinstance(spec, int):
            return spec
        needle = clean_text(spec).lower()
        for index, cell in enumerate(header):
            if clean_text(cell).lower() == needle:
                return index
        return None

    def cell(self, cells: list, index: Optional[int]) -> str:
        if index is None or index >= len(cells):
            return ""
        return clean_text(cells[index])

    def raw(self, cells, index):
        return None if index is None else cells[index] if index < len(cells) else ""

    def stock_signal(self, cells, index, column):
        return normalize_availability(self.raw(cells, index), self.profile.code, column,
                                      self.availability_config)

    def records(self, report, *, path=None) -> list:
        raise NotImplementedError


class ThreeLogicSource(FilePriceSource):
    """Прайс 3Logic: цена в долларах и в рублях, наличие `есть`/`Резерв`."""

    def records(self, report, *, path=None) -> list:
        header, rows, path = self.read_table(path)
        report.note(f"3logic: файл {path.name}")
        idx = {name: self.resolve(header, name) for name in
               ("Раздел", "Подраздел 1", "Подраздел 2", "Бренд", "Артикул", "Partnumber",
                "Наименование", "Цена $", "Курс", "Руб.", "Наличие", "Объем за шт.",
                "Брутто", "Гарантия, мес")}
        if idx["Артикул"] is None or idx["Руб."] is None:
            raise ValueError("3logic: в шапке нет обязательных колонок Артикул и Руб.")
        result: list = []
        for row_number, cells in rows:
            external_id = normalize_sku(self.cell(cells, idx["Артикул"]))
            if not external_id:
                report.skip(row_number, "no_sku")
                continue
            name = self.cell(cells, idx["Наименование"])
            amount = parse_decimal(self.cell(cells, idx["Руб."]))
            if amount is None or amount < 0:
                amount = None
                report.skip(row_number, "no_price", external_id)
            path_parts = tuple(part for part in (
                self.cell(cells, idx["Раздел"]),
                self.cell(cells, idx["Подраздел 1"]),
                self.cell(cells, idx["Подраздел 2"])) if part)
            signal = self.stock_signal(cells, idx["Наличие"], "availability")
            availability = {"available": "in_stock", "reserved": "reserved",
                            "absent": "out_of_stock"}.get(signal.status, "unknown")
            properties = []
            for label, column in (("Объём", "Объем за шт."), ("Брутто, кг", "Брутто"),
                                  ("Гарантия, мес", "Гарантия, мес")):
                value = self.cell(cells, idx[column])
                if value:
                    properties.append((label, value))
            result.append(SourceRecord(
                external_id=external_id,
                name=name or None,
                mpn=self.cell(cells, idx["Partnumber"]) or None,
                brand=self.cell(cells, idx["Бренд"]) or None,
                category_path=path_parts,
                properties=tuple(properties),
                prices=(("end_user_web", amount, self.profile.default_currency),) if amount is not None else (),
                availability=availability,
                stock_evidence=(("warehouse", signal),),
                city="Москва",
                row_number=row_number,
                weight_kg=parse_decimal(self.cell(cells, idx["Брутто"])),
                volume_m3=parse_decimal(self.cell(cells, idx["Объем за шт."])),
                warranty=self.cell(cells, idx["Гарантия, мес"]) or None))
            report.count("products")
        return result


class SoftTroniSource(FilePriceSource):
    """Склад-прайс SoftTroni: цены в трёх валютах, остатки по складам."""

    def records(self, report, *, path=None) -> list:
        header, rows, path = self.read_table(path)
        report.note(f"softtroni: файл {path.name}")
        idx = {name: self.resolve(header, name) for name in
               ("vendor", "sku", "name", "rrc", "price", "sale")}
        expected_columns = {"sku": "артикул", "rrc": "ррц", "price": "цена"}
        if any(self.cell(header, idx[key]).casefold() != value for key, value in expected_columns.items()):
            raise ValueError("softtroni: обязательные колонки смещены или отсутствуют")
        result: list = []
        for row_number, cells in rows:
            sku = self.cell(cells, idx["sku"])
            if sku in ("0", ""):
                report.skip(row_number, "group_header")
                continue
            external_id = normalize_sku(sku)
            if not external_id:
                report.skip(row_number, "no_sku")
                continue
            prices: list = []
            for column, price_type in (("rrc", "end_user_web"), ("price", "order"),
                                       ("sale", "sale")):
                parsed = parse_money(self.cell(cells, idx[column]))
                if parsed is None or parsed[0] < 0:
                    continue
                amount, currency = parsed
                prices.append((price_type, amount, currency or self.profile.default_currency))
            if not prices:
                report.skip(row_number, "no_price", external_id)
            stocks: list = []
            evidence = []
            for warehouse in self.profile.warehouses:
                for column, index, location in (
                    ("free", warehouse.free, warehouse.id),
                    ("reserve", warehouse.reserve, f"{warehouse.id}-reserve"),
                    ("transit", warehouse.transit_qty, f"{warehouse.id}-transit"),
                ):
                    if index is None:
                        continue
                    signal = self.stock_signal(cells, index, f"{warehouse.id}.{column}")
                    if column == "free" and signal.status == "unknown" and not clean_text(signal.raw):
                        on_hand = self.raw(cells, warehouse.on_hand)
                        reserved = self.raw(cells, warehouse.reserve)
                        on_hand_qty, reserve_qty = parse_int(on_hand), parse_int(reserved)
                        if all(q is not None and q >= 0 for q in (on_hand_qty, reserve_qty)):
                            signal = observation(f"on_hand={on_hand}; reserve={reserved}", "warehouse",
                                                 signal.profile_version,
                                                 quantity=Decimal(max(0, on_hand_qty - reserve_qty)))
                    if signal.quantity is not None and signal.quantity != signal.quantity.to_integral_value():
                        signal = observation(signal.raw, signal.location_type, signal.profile_version)
                    if signal.status == "unknown" and not clean_text(signal.raw):
                        continue
                    if column == "reserve" and signal.status == "absent":
                        continue
                    eta = parse_date(self.cell(cells, warehouse.transit_eta)) if column == "transit" else None
                    stocks.append((location, signal.quantity, warehouse.label, eta))
                    evidence.append((location, signal))
            availability = "in_stock" if any(s.status == "available" for _, s in evidence) else "unknown"
            result.append(SourceRecord(
                external_id=external_id,
                name=self.cell(cells, idx["name"]) or None,
                mpn=external_id,
                brand=self.cell(cells, idx["vendor"]) or None,
                category_path=(),
                prices=tuple(prices),
                stocks=tuple(stocks),
                stock_evidence=tuple(evidence),
                availability=availability,
                must_keep_rrc=True,
                city="Москва",
                row_number=row_number))
            report.count("products")
        return result


class H3cSource(FilePriceSource):
    """Наличие H3C: код товара, количество и аналоги; цен в файле нет."""

    def records(self, report, *, path=None) -> list:
        header, rows, path = self.read_table(path)
        report.note(f"h3c: файл {path.name}")
        idx = {name: self.resolve(header, name) for name in
               ("code", "name", "description", "qty", "cisco", "huawei")}
        if idx["code"] is None or idx["qty"] is None:
            raise ValueError("h3c: в шапке нет обязательных колонок Product Code и Qty")
        merged: dict = {}
        source_quantities = {}
        category: tuple = ()
        for row_number, cells in rows:
            code = self.cell(cells, idx["code"])
            product_name = self.cell(cells, idx["name"])
            signal = self.stock_signal(cells, idx["qty"], "qty")
            quantity = signal.quantity
            if not product_name and not self.cell(cells, idx["qty"]):
                if code:
                    category = (code,)
                report.skip(row_number, "category_header")
                continue
            if not code:
                report.skip(row_number, "no_sku")
                continue
            key = normalize_sku(code)
            source_quantities.setdefault(key, []).append(signal)
            entry = merged.get(key)
            if entry is None:
                properties = []
                cisco = self.cell(cells, idx["cisco"])
                huawei = self.cell(cells, idx["huawei"])
                if cisco:
                    properties.append(("Аналог Cisco", cisco))
                if huawei:
                    properties.append(("Аналог Huawei", huawei))
                description = self.cell(cells, idx["description"])
                if description:
                    properties.insert(0, ("Описание", description))
                entry = SourceRecord(
                    external_id=key, name=product_name or None, mpn=key, brand="H3C",
                    category_path=category, properties=tuple(properties), prices=(),
                    stocks=(), availability="unknown", city="Москва", row_number=row_number)
                merged[key] = entry
            if quantity is None or quantity < 0:
                report.skip(row_number, "unknown_quantity", key)
                continue
            total = (entry.stocks[0][1] if entry.stocks else Decimal(0)) + quantity
            merged[key] = SourceRecord(
                external_id=entry.external_id, name=entry.name, mpn=entry.mpn, brand=entry.brand,
                category_path=entry.category_path, properties=entry.properties, prices=(),
                stocks=(("h3c", total, "Склад H3C", None),),
                availability="in_stock" if total > 0 else "out_of_stock",
                city="Москва", row_number=entry.row_number)
        result = []
        for key, entry in merged.items():
            signals = source_quantities[key]
            raw = " | ".join(s.raw or "" for s in signals)
            total = entry.stocks[0][1] if entry.stocks else None
            if total is None:
                signal = next((s for s in signals if s.status == "available"), signals[0])
                combined = replace(signal, raw=raw)
            else:
                lower_bound = any(s.quantity_kind != "exact" for s in signals)
                combined = observation(raw, "warehouse", signals[0].profile_version,
                                       quantity=total, lower_bound=lower_bound)
            availability = "in_stock" if combined.status == "available" else entry.availability
            result.append(replace(entry, availability=availability, stock_evidence=(("h3c", combined),)))
        report.count("products", len(result))
        return result


class ServerStockSource(FilePriceSource):
    """Матрица наличия серверов: ТТХ в свойствах, наличие маркерами."""

    def records(self, report, *, path=None) -> list:
        header, rows, path = self.read_table(path)
        report.note(f"servers_stock: файл {path.name}")
        idx = {name: self.resolve(header, name) for name in
               ("vendor", "model", "form", "cpu", "memory", "disks", "pcie", "psu",
                "stock", "transit")}
        if idx["model"] is None or idx["stock"] is None or idx["transit"] is None:
            raise ValueError("servers_stock: отсутствуют колонки Модель, Склад или Транзит")
        result: list = []
        for row_number, cells in rows:
            model = self.cell(cells, idx["model"])
            vendor = self.cell(cells, idx["vendor"])
            if not model:
                report.skip(row_number, "no_model")
                continue
            external_id = normalize_sku(model)
            properties = []
            for label, column in (("Форм-фактор", "form"), ("Процессор", "cpu"),
                                  ("Память", "memory"), ("Диски", "disks"),
                                  ("PCIe", "pcie"), ("PSU", "psu")):
                value = self.cell(cells, idx[column])
                if value:
                    properties.append((label, value))
            availability = "unknown"
            warehouse = self.stock_signal(cells, idx["stock"], "stock")
            transit = self.stock_signal(cells, idx["transit"], "transit")
            if warehouse.status == "available":
                availability = "in_stock"
            elif transit.status == "transit":
                availability = "on_order"
            elif warehouse.status == "absent":
                availability = "out_of_stock"
            result.append(SourceRecord(
                external_id=external_id,
                name=f"{model} ({vendor})" if vendor else model,
                mpn=external_id, brand=vendor or None,
                category_path=("Серверы",), properties=tuple(properties), prices=(),
                availability=availability,
                stock_evidence=(("warehouse", warehouse), ("transit", transit)),
                city="Москва", row_number=row_number))
            report.count("products")
        return result


PROFILES = {
    "3logic": PriceSourceProfile(
        code="3logic", supplier_code="three_logic", supplier_name="3Logic",
        file_patterns=("3Logic*.xlsx", "3logic*.xlsx"), file_format="xlsx",
        sheet="Sheet", header_row=4, data_start=5,
        columns={"Раздел": "Раздел", "Подраздел 1": "Подраздел 1",
                  "Подраздел 2": "Подраздел 2", "Бренд": "Бренд",
                  "Артикул": "Артикул", "Partnumber": "Partnumber",
                  "Наименование": "Наименование", "Цена $": "Цена $",
                  "Курс": "Курс", "Руб.": "Руб.", "Наличие": "Наличие",
                  "Объем за шт.": "Объем за шт.", "Брутто": "Брутто",
                  "Гарантия, мес": "Гарантия, мес"}),
    "softtroni": PriceSourceProfile(
        code="softtroni", supplier_code="softtroni", supplier_name="SoftTroni",
        file_patterns=("Stock*.xls", "Stock*.xlsx"), file_format="xls",
        sheet="Stocks", header_row=3, data_start=4,
        columns={"vendor": 0, "sku": 1, "name": 2, "rrc": 3, "price": 4, "sale": 5},
        warehouses=(
            Warehouse("msk", "Москва", on_hand=6, reserve=7, free=8, transit_qty=9, transit_eta=10),
            Warehouse("msk-remote", "Удалённые склады", transit_qty=11),
            Warehouse("nsk", "Новосибирск", on_hand=12, reserve=13, free=14, transit_qty=15),
            Warehouse("kras-221", "Красноярск (391) 221", on_hand=16, reserve=17, free=18),
            Warehouse("kras-256", "Красноярск (391) 256", on_hand=19, reserve=20, free=21),
            Warehouse("omsk", "Омск", on_hand=22, reserve=23, free=24),
            Warehouse("vladivostok", "Владивосток", on_hand=25, reserve=26, free=27),
            Warehouse("barnaul", "Барнаул", on_hand=28, reserve=29, free=30)),
        notes=("колонки 31-33 в файле без заголовков не интерпретируются и не разбираются",)),
    "h3c": PriceSourceProfile(
        code="h3c", supplier_code="h3c", supplier_name="H3C",
        file_patterns=("*H3C*.xlsx", "*h3c*.xlsx"), file_format="xlsx",
        sheet="Лист1", header_row=0, data_start=1,
        columns={"code": "Product Code", "name": "Product Name",
                  "description": "Description", "qty": "Qty",
                  "cisco": "Аналог от Cisco", "huawei": "Аналог от Huawei"}),
    "servers_stock": PriceSourceProfile(
        code="servers_stock", supplier_code="servers_stock", supplier_name="Серверы (склад+транзит)",
        file_patterns=("*СКЛАД_ТРАНЗИТ*.xlsx", "*склад_транзит*.xlsx"), file_format="xlsx",
        sheet="Склад + Транзит", header_row=0, data_start=1,
        columns={"vendor": "Вендор", "model": "Модель", "form": "Форм-фактор",
                  "cpu": "Процессор", "memory": "Память", "disks": "Диски",
                  "pcie": "PCIe", "psu": "PSU", "stock": "Склад",
                  "transit": "Транзит"}),
}

SOURCE_CLASSES = {
    "3logic": ThreeLogicSource,
    "softtroni": SoftTroniSource,
    "h3c": H3cSource,
    "servers_stock": ServerStockSource,
}


def get_source(code: str, *, price_dir: str) -> FilePriceSource:
    """Источник по коду профиля."""
    key = str(code or "").strip().lower()
    if key not in SOURCE_CLASSES:
        raise ValueError(f"Неизвестный профиль источника: {code}. Доступные: "
                         f"{', '.join(sorted(SOURCE_CLASSES))}")
    return SOURCE_CLASSES[key](PROFILES[key], price_dir=price_dir)