# Модуль: Supplier Adapters

**Статус:** `[ПРОВЕРЕНО]` — контракт реализован и покрыт тестами

## Назначение

Подключение поставщиков к системе по единому контракту. Ядро не знает ни одного поставщика (ADR-004).

## Контракт

`supplier_contract.py`, версия `1.0`:

```
class SupplierAdapter(Protocol):
    supplier_code: str
    contract_version: str
    def get_categories(self) -> Sequence[SupplierCategory]: ...
    def get_offers(self, category_ids, shipment_city, **options) -> Sequence[SupplierOffer]: ...
    def get_content(self, external_product_ids) -> Sequence[SupplierContent]: ...
```

Типы данных: `SupplierCategory`, `SupplierProduct`, `SupplierPrice`, `SupplierStock`, `SupplierOffer`, `SupplierProperty`, `SupplierContent`. Денежные и количественные значения — только `Decimal`.

## Файловые поставщики (0.7.0, ADR-020)

Формат прайс-файла описывает профиль в `price_sources.py`: шаблоны имён файлов, лист, строки шапки, соответствие колонок полям, склады и типы цен. Список профилей:

| Профиль | Поставщик | Файл | Что из него берётся |
|---|---|---|---|
| `3logic` | 3Logic (`three_logic`) | `3Logic*.xlsx` | разделы, артикул, Partnumber, цена в рублях, наличие, вес и объём |
| `softtroni` | SoftTroni (`softtroni`) | `Stock*.xls` | вендор, артикул, РРЦ/Цена/Распродажа, остатки по восьми складам |
| `h3c` | H3C (`h3c`) | `*H3C*.xlsx` | код товара, наименование, количество, аналоги Cisco/Huawei |
| `servers_stock` | Серверы (`servers_stock`) | `*СКЛАД_ТРАНЗИТ*.xlsx` | вендор, модель, ТТХ, наличие по складу и транзиту |

Цены приводятся к рублям по курсу поставщика (`currency_rates.py`): вручную, с доверенного сайта ЦБ РФ или из локального файла. Курс, источник и дата сохраняются в журнале разбора `price_file_imports`.

Регистрация поставщиков — `python register_file_suppliers.py --price-dir /data/prices`. Каталог прайсов подключается в Compose как `./data/prices:/data/prices:ro`.

## Реализации

| Адаптер | Код | Назначение |
|---|---|---|
| OCS | `ocs_adapter.py` | Боевой поставщик (HTTP API) |
| Файловый прайс | `adapters/file_price.py` | Поставщик, чьи цены и остатки лежат в Excel-файле (ADR-020) |
| Demo | `adapters/test_supplier.py` | Детерминированный тестовый поставщик через тот же pipeline |

## OCS Client

`ocs_client.py` — только стандартная библиотека Python:

- токен в заголовке `X-API-Key`;
- лимит запросов в час со скользящим окном, счётчик в файле, переживает перезапуск;
- повторы при 429, 5xx и сетевых сбоях с нарастающей паузой;
- понятная диагностика 401 и 403: неверный токен или IP вне белого списка;
- `verify_tls` — управление проверкой сертификата;
- тайм-аут запроса.

## Обязательные свойства

- Реализация только через общий интерфейс.
- Соблюдение лимитов реестра: паузы, тайм-ауты, число повторов.
- Аутентификация из конфигурации поставщика, не из кода.
- Устойчивость к ошибкам источника.

## Тесты

`tests/test_adapter.py` — 9 тестов: преобразование payload OCS в контракт, соответствие `supplier_code`, соответствие версии контракта. Прогнаны в среде сверки: **9 passed**.
