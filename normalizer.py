"""Нормализация данных поставщиков — отдельный модуль (релиз 0.7.0, ADR-020).

Модуль собирает правила, которые раньше были распределены между `supplier_contract.py`,
`ocs_adapter.py` и `importer.py`:

* строки: неразрывные пробелы, невидимые символы, лишние пробелы;
* числа: запятая и точка как десятичный разделитель, пробелы как разделитель тысяч;
* деньги: сумма вместе с валютой (`1000,00 EUR`, `85.1293 USD`);
* даты: `27.12.2026`, `2026-08-20`, значение `Приемка` — это не дата;
* идентификаторы: артикул, Partnumber, ключ для сопоставления;
* наличие: `есть`, `Резерв`, `нет` — в единый словарь статусов.

Нормализация не меняет смысл данных: неразбираемое значение не превращается в ноль,
оно фиксируется в отчёте как пропущенное. Только стандартная библиотека.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Optional

ZERO_WIDTH = "\u200b\u200c\u200d\ufeff"
SPACES = "\u00a0\u202f\u2009\u200a"

CURRENCY_ALIASES = {
    "RUB": "RUB", "РУБ": "RUB", "РУБ.": "RUB", "₽": "RUB", "RUR": "RUB",
    "USD": "USD", "$": "USD", "ДОЛЛ": "USD",
    "EUR": "EUR", "€": "EUR", "ЕВРО": "EUR",
}

AVAILABILITY = {
    "есть": "in_stock", "в наличии": "in_stock", "in stock": "in_stock",
    "на складе": "in_stock", "да": "in_stock", "1": "in_stock", "true": "in_stock",
    "резерв": "reserved", "reserved": "reserved", "в резерве": "reserved",
    "нет": "out_of_stock", "out of stock": "out_of_stock", "нет в наличии": "out_of_stock",
    "под заказ": "on_order", "on order": "on_order",
}


def clean_text(value) -> str:
    """Чистая строка без невидимых символов и схлопнутых пробелов."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    for ch in ZERO_WIDTH:
        text = text.replace(ch, "")
    for ch in SPACES:
        text = text.replace(ch, " ")
    text = text.replace("\u000b", " ").replace("\n", " ").replace("\r", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_decimal(value) -> Optional[Decimal]:
    """Число из строки вида `1 234,56`, `948.41`, `85,1293`.

    Разделитель тысяч и десятичный разделитель различаются по числу цифр после
    последнего разделителя: 1-2 цифры — дробная часть, 3 и больше — тысячи.
    Нераспознанное значение возвращает None, а не ноль.
    """
    text = clean_text(value)
    if not text:
        return None
    if not re.fullmatch(r"[+-]?[0-9][0-9 ,.]*", text) or text[-1] in ",.":
        return None
    if " " in text and not re.fullmatch(r"[+-]?[0-9]{1,3}( [0-9]{3})+([,.][0-9]+)?", text):
        return None
    text = text.replace(" ", "")
    if "," in text and "." in text:
        decimal = "," if text.rfind(",") > text.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        head, _, fraction = text.rpartition(decimal)
        if not re.fullmatch(rf"[+-]?[0-9]{{1,3}}(?:{re.escape(thousands)}[0-9]{{3}})+", head):
            return None
        text = f"{head.replace(thousands, '')}.{fraction}"
    elif "," in text:
        head, _, tail = text.rpartition(",")
        if re.fullmatch(r"[+-]?[0-9]{1,3}(,[0-9]{3})+", text):
            text = text.replace(",", "")
        elif "," not in head:
            text = f"{head}.{tail}"
        else:
            return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number


def parse_int(value) -> Optional[int]:
    number = parse_decimal(value)
    return int(number) if number is not None and number == number.to_integral_value() else None


def parse_money(value, *, number_parser=parse_decimal) -> Optional[tuple[Decimal, str]]:
    """Сумма и валюта из строки вида `1000,00 EUR` или `948.41` + код валюты."""
    text = clean_text(value)
    if not text:
        return None
    match = re.match(r"^(?P<num>[0-9\s.,+-]+?)\s*(?P<cur>[A-Za-zА-Яа-я]{3,4}\.?|[$€₽])?$", text)
    if not match:
        return None
    amount = number_parser(match.group("num"))
    if amount is None:
        return None
    raw_currency = (match.group("cur") or "").upper()
    currency = CURRENCY_ALIASES.get(raw_currency)
    if currency is None and match.group("cur"):
        return None
    return amount, currency


def parse_date(value) -> Optional[str]:
    """Дата в ISO-формате; текст вроде `Приемка` датой не является."""
    text = clean_text(value)
    if not text:
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()[:10]
        except Exception:
            return None
    for pattern in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%y", "%m/%d/%Y"):
        try:
            from datetime import datetime

            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def normalize_sku(value) -> str:
    """Ключ артикула: верхний регистр, без лишних пробелов."""
    return clean_text(value).upper()


def sku_key(value) -> str:
    """Ключ для сопоставления: только буквы и цифры, верхний регистр."""
    text = clean_text(value).upper().replace("Ё", "Е")
    return re.sub(r"[^A-ZА-Я0-9]", "", text)


def title_key(value) -> str:
    """Ключ названия для сопоставления: нижний регистр, без пунктуации."""
    text = clean_text(value).lower().replace("ё", "е")
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[^0-9a-zа-я]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_availability(value) -> str:
    """Единый статус наличия: in_stock / reserved / out_of_stock / on_order / unknown."""
    text = clean_text(value).lower()
    if not text:
        return "unknown"
    if text in AVAILABILITY:
        return AVAILABILITY[text]
    number = parse_int(text)
    if number is not None and number >= 0:
        return "in_stock" if number > 0 else "out_of_stock"
    return "unknown"


@dataclass
class NormalizationReport:
    """Журнал нормализации: что пропущено и почему."""

    source: str = ""
    counters: dict = field(default_factory=dict)
    skipped: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def count(self, field_name: str, amount: int = 1) -> None:
        self.counters[field_name] = self.counters.get(field_name, 0) + amount

    def skip(self, row_number: int, reason: str, detail: str = "") -> None:
        self.skipped.append({"row": row_number, "reason": reason, "detail": detail})
        self.count("skipped")

    def note(self, text: str) -> None:
        self.notes.append(text)

    def summary(self) -> dict:
        return {"source": self.source, "counters": dict(self.counters),
                "skipped_count": len(self.skipped), "notes": list(self.notes)}