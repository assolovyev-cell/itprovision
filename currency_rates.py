"""Курсы валют для файловых прайсов (релиз 0.7.0).

Источник курса выбирается для каждого поставщика отдельно:

* `manual`  — курсы заданы вручную в конфигурации поставщика (с датой);
* `cbr`    — курсы берутся с доверенного сайта Центрального банка РФ
             (`cbr.ru`, официальный XML-дневник);
* `json`   — курсы читаются из локального JSON-файла (работа без сети);
* `auto`   — сначала ручные значения, затем доверенный сайт.

Курс хранится вместе с источником и датой: цена в рублях всегда сопровождается
происхождением конвертации. Если курса нет — цена пропускается с записью в
журнал разбора, а не заменяется нулём.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional


RATE_TTL_DAYS = 3  # 72 hours from midnight Moscow time, legacy DATE precision
MOSCOW = timezone(timedelta(hours=3))

CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"
# The old cache assigned today to missing XML Date. Its rows cannot prove
# the effective date. Use a new namespace in the existing source TEXT column.
CBR_CACHE_SOURCE = "cbr_verified_xml_v1"
MAX_CBR_BYTES = 1_000_000
logger = logging.getLogger(__name__)


class RateError(Exception):
    """Курс валюты получить не удалось."""


@dataclass(frozen=True)
class Rate:
    currency: str
    rate: Decimal
    source: str
    as_of: str

    def describe(self) -> str:
        return f"{self.currency}={self.rate} ({self.source}, {self.as_of})"


def _today() -> str:
    return datetime.now(MOSCOW).date().isoformat()


def _positive_decimal(value) -> Decimal:
    """Strict FX syntax: decimal comma or dot, no thousands/currency suffix."""
    if isinstance(value, Decimal):
        result = value  # normalized Decimal can use scientific notation internally
    else:
        text = str(value).strip()
        if not re.fullmatch(r"[0-9]+(?:[.,][0-9]+)?", text):
            raise RateError("Некорректное числовое значение курса или номинала")
        try:
            result = Decimal(text.replace(",", "."))
        except InvalidOperation as exc:
            raise RateError("Некорректное число") from exc
    if not result.is_finite() or result <= 0:
        raise RateError("Курс и номинал должны быть положительными")
    return result


def _iso_date(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise RateError("Требуется явная дата курса YYYY-MM-DD")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise RateError("Некорректная дата курса") from exc


def _validate_rate(rate: Rate, code: str, *, source: Optional[str] = None,
                   requested_date: Optional[str] = None) -> Rate:
    if rate.currency != code or (source is not None and rate.source != source):
        raise RateError("Курс не соответствует валюте или источнику")
    _positive_decimal(rate.rate)
    effective = date.fromisoformat(_iso_date(rate.as_of))
    age = (date.fromisoformat(_today()) - effective).days
    if requested_date is not None and effective > date.fromisoformat(_iso_date(requested_date)):
        raise RateError("Курс ещё не действует на запрошенную дату")
    if age < 0 or age >= RATE_TTL_DAYS:
        raise RateError("Курс ещё не действует или просрочен (TTL 72 часа)")
    return rate


def fetch_cbr_rates(on_date: Optional[str] = None, *, timeout: int = 15) -> dict:
    """Курсы ЦБ РФ на дату из официального XML-дневника."""
    # Without date_req CBR may return the latest *published*, not effective, rate.
    requested = _iso_date(on_date) if on_date is not None else _today()
    url = f"{CBR_URL}?date_req={date.fromisoformat(requested):%d/%m/%Y}"
    request = urllib.request.Request(url, headers={"User-Agent": "ITProvision/0.7.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(MAX_CBR_BYTES + 1)
    except Exception as exc:
        raise RateError("Курсы ЦБ РФ недоступны") from exc
    return parse_cbr_rates(payload)


def parse_cbr_rates(payload: bytes) -> dict:
    """Разбор XML-дневника ЦБ РФ в курсы: валюта -> Rate."""
    if len(payload) > MAX_CBR_BYTES or b"<!DOCTYPE" in payload or b"<!ENTITY" in payload:
        raise RateError("Курсы ЦБ РФ: недопустимый XML")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise RateError(f"Курсы ЦБ РФ: не разобран XML ({exc})") from exc
    if root.tag != "ValCurs":
        raise RateError("Курсы ЦБ РФ: неверный корневой элемент")
    raw_date = root.get("Date")
    try:
        if not raw_date or not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", raw_date):
            raise ValueError("missing or malformed Date")
        as_of = datetime.strptime(raw_date, "%d.%m.%Y").date().isoformat()
    except ValueError as exc:
        raise RateError("Курсы ЦБ РФ: отсутствует или некорректна дата") from exc
    rates: dict = {}
    for valute in root.iter("Valute"):
        code = (valute.findtext("CharCode") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code) or code in rates:
            raise RateError("Курсы ЦБ РФ: некорректный или повторный код валюты")
        nominal = _positive_decimal(valute.findtext("Nominal"))
        if nominal != nominal.to_integral_value():
            raise RateError("Курсы ЦБ РФ: номинал должен быть целым")
        value = _positive_decimal(valute.findtext("Value"))
        rates[code] = Rate(code, value / nominal, "cbr", as_of)
    if not rates:
        raise RateError("Курсы ЦБ РФ: ответ без валют")
    return rates


def store_rates(rates: dict, *, source: str) -> None:
    """Best-effort compatibility cache for validated official XML only.

    Never write manual/JSON/monitoring observations into this namespace.
    Only the CBR fetch path calls this function. No schema changes.
    """
    if source != "cbr":
        raise RateError("В кэш ЦБ разрешены только официальные курсы")
    for code, rate in rates.items():
        _validate_rate(rate, code, source="cbr")
    try:
        from db import connect
        with connect() as conn:
            for rate in rates.values():
                conn.execute("""INSERT INTO currency_rates(currency,rate,source,as_of)
                  VALUES (%s,%s,%s,%s) ON CONFLICT (currency,as_of,source) DO UPDATE
                  SET rate=EXCLUDED.rate, fetched_at=now()""",
                             (rate.currency, rate.rate, CBR_CACHE_SOURCE, rate.as_of))
    except Exception:
        # Do not log DSNs/credentials or provider response bodies.
        logger.warning("Не удалось сохранить проверенный кэш курсов ЦБ")


def cached_rate(currency: str, as_of: str) -> Optional[Rate]:
    """Read only the post-fix official cache; never trust legacy CBR rows."""
    try:
        from db import connect
        with connect() as conn:
            row = conn.execute("""SELECT currency,rate,source,as_of FROM currency_rates
              WHERE currency=%s AND as_of=%s AND source=%s ORDER BY fetched_at DESC LIMIT 1""",
                               (str(currency).upper(), as_of, CBR_CACHE_SOURCE)).fetchone()
    except Exception:
        logger.warning("Не удалось прочитать проверенный кэш курсов ЦБ")
        return None
    if row is None or row["source"] != CBR_CACHE_SOURCE:
        return None
    try:
        return _validate_rate(Rate(row["currency"], Decimal(str(row["rate"])),
                                  "cbr", str(row["as_of"])), currency.upper(),
                              source="cbr", requested_date=as_of)
    except (RateError, InvalidOperation):
        return None


def load_json_rates(path: str) -> dict:
    """Курсы из локального JSON: каждая валюта требует явной даты."""
    target = Path(path)
    if not target.is_file():
        raise RateError(f"Файл курсов не найден: {target}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"), parse_float=Decimal)
    except Exception as exc:
        raise RateError(f"Файл курсов не разобран: {exc}") from exc
    if not isinstance(payload, dict):
        raise RateError("Файл курсов: ожидается объект валют")
    rates: dict = {}
    for currency, value in payload.items():
        code = str(currency).strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code) or code in rates or not isinstance(value, dict):
            raise RateError("Файл курсов: ожидается уникальная валюта с курсом и датой")
        amount = _positive_decimal(value.get("rate"))
        as_of = _iso_date(value.get("date"))
        source = str(value.get("source") or "json")
        rates[code] = Rate(code, amount, source, as_of)
    return rates


class RateProvider:
    """Курсы для одного поставщика: ручные значения, доверенный сайт или файл."""

    def __init__(self, *, manual: Optional[dict] = None, source: str = "manual",
                 as_of: Optional[str] = None, json_path: Optional[str] = None,
                 http_timeout: int = 15, allow_network: bool = True):
        self.source = str(source or "manual").strip().lower()
        if self.source not in {"manual", "cbr", "json", "auto"}:
            raise RateError("Неизвестный расчётный источник курса")
        self.as_of = as_of  # explicit manual date only; never synthesize provenance
        self.json_path = json_path
        self.http_timeout = http_timeout
        self.allow_network = allow_network
        self._remote_cache: dict = {}
        self._remote_query_date: Optional[str] = None
        self._manual: dict = {}
        for currency, value in (manual or {}).items():
            code = str(currency).strip().upper()
            try:
                amount = _positive_decimal(value.get("rate") if isinstance(value, dict) else value)
            except RateError:
                continue
            manual_date = value.get("date", self.as_of) if isinstance(value, dict) else self.as_of
            manual_source = str(value.get("source") or "manual") if isinstance(value, dict) else "manual"
            self._manual[code] = Rate(code, amount, manual_source, manual_date)

    def _remote(self, code: str, query_date: str) -> Rate:
        # A long-lived provider must refresh on date rollover even within TTL.
        if self._remote_query_date != query_date:
            self._remote_cache.clear()
            self._remote_query_date = query_date
        # Shared DB cache is only official CBR; local provider cache is isolated.
        previous = self._remote_cache.get(code)
        if previous is not None:
            try:
                return _validate_rate(previous, code, requested_date=query_date)
            except RateError:
                self._remote_cache.pop(code, None)
        if self.source == "cbr" and self.allow_network:
            cached = cached_rate(code, query_date)
            if cached is not None:
                try:
                    result = _validate_rate(cached, code, source="cbr", requested_date=query_date)
                    self._remote_cache[code] = result
                    return result
                except RateError:
                    pass  # wrong source / expired / malformed: refresh official data
        if self.source in ("cbr", "auto", "json") and self.json_path:
            try:
                rates = load_json_rates(self.json_path)
                result = _validate_rate(rates[code], code, requested_date=query_date)
            except (RateError, KeyError) as exc:
                if self.source != "auto":
                    raise RateError("Запрошенный курс отсутствует или недействителен в JSON") from exc
            else:
                self._remote_cache.update(rates)
                return result
        if self.source in ("cbr", "auto"):
            if not self.allow_network:
                raise RateError("Сеть запрещена, а действительного курса нет")
            rates = fetch_cbr_rates(query_date, timeout=self.http_timeout)
            # Never persist an invalid effective observation as usable cache.
            valid = {}
            for currency, rate in rates.items():
                valid[currency] = _validate_rate(rate, currency, source="cbr", requested_date=query_date)
            store_rates(valid, source="cbr")
            self._remote_cache.update(valid)
            if code in valid:
                return valid[code]
        raise RateError(f"Курс {code} не найден в источнике {self.source}")

    def get(self, currency: str, *, on_date: Optional[str] = None) -> Rate:
        code = str(currency or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise RateError("Не указана корректная валюта для конвертации")
        if code == "RUB":
            return Rate("RUB", Decimal(1), "identity", on_date or self.as_of or _today())
        query_date = _iso_date(on_date) if on_date is not None else (
            _iso_date(self.as_of) if self.source == "cbr" and self.as_of is not None else _today())
        if query_date > _today():
            raise RateError("Нельзя использовать курс на будущую дату")
        # Existing explicit configuration: CBR online first, manual fallback;
        # auto/manual prefer manual; every path must pass the same TTL gate.
        if self.source == "cbr" and self.allow_network:
            try:
                return self._remote(code, query_date)
            except RateError:
                if code not in self._manual:
                    raise
        if code in self._manual:
            return _validate_rate(self._manual[code], code, requested_date=query_date)
        if self.source == "manual":
            raise RateError(f"Курс {code} не задан вручную для поставщика")
        return self._remote(code, query_date)

    def to_rub(self, amount: Decimal, currency: str) -> tuple:
        """Сумма в рублях и использованный курс."""
        rate = self.get(currency)
        return (amount * rate.rate).quantize(Decimal("0.01")), rate

    def describe(self) -> dict:
        return {code: rate.describe() for code, rate in sorted(self._manual.items())}
