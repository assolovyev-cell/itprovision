# Реестр готовности модулей

**Версия документа:** 2.1 · **Дата:** 2026-12-06 · **Код:** 0.7.1-dev

| Модуль / функция | Код / артефакт | Статус | Подтверждение / ограничение |
|---|---|---|---|
| PostgreSQL schema | `migrations/001..009`, `db.py` | `[ПРОВЕРЕНО]` | миграции повторно применены; drift 005/006 восстановлен |
| SupplierAdapter | `supplier_contract.py` | `[ПРОВЕРЕНО]` | OCS и Demo integration |
| OCS adapter/client | `ocs_adapter.py`, `ocs_client.py` | `[ПРОВЕРЕНО]` | FULL_SYNC 140/140, повтор без дублей |
| File price adapters | `adapters/file_price.py`, `price_sources.py` | `[ПРОВЕРЕНО]` | 3Logic 8224, SoftTroni 2216, H3C 109, servers_stock 18 |
| Import Engine | `importer.py` | `[ПРОВЕРЕНО]` | транзакционность, partial-response safety, no duplicates |
| Normalizer | `normalizer.py` | `[ПРОВЕРЕНО]` | unit tests в составе 133 |
| Currency rates | `currency_rates.py` | `[ПРОВЕРЕНО]` | тестовый импорт SoftTroni: 962 conversion, RUB; operational rates require maintenance |
| Matching | `matching.py` | `[ПРОВЕРЕНО]` | MPN+brand auto-match, name-only review, manual confirm, duplicate guard |
| Pricing | `pricing.py` | `[ПРОВЕРЕНО]` | hierarchy, best offer, RRC floor, history, stale price preservation |
| Supplier registry | `supplier_registry.py` | `[ПРОВЕРЕНО]` | integration test |
| Scheduler | `scheduler_service.py`, `schedule_utils.py` | `[ПРОВЕРЕНО]` | due enqueue, idempotency, next-run, heartbeat |
| PostgreSQL queue | `sync_jobs` | `[ПРОВЕРЕНО]` | migration/drift and queue tests |
| Worker | `worker.py` | `[ПРОВЕРЕНО]` | FULL_SYNC end-to-end |
| HTTP API | `api.py`, `api_core.py`, `api_service.py` | `[ПРОВЕРЕНО]` | T-01…T-10, A-05, A-11 |
| Creatium connector | `creatium_connector.py`, `api.py` | `[РЕАЛИЗОВАНО, НЕ ПРОВЕРЕНО]` | 14/14 connector unit tests passed; PostgreSQL/Docker integration and Creatium cabinet check pending |
| Publisher / publication journal | `master_categories`, `master_product_categories`, `publisher_settings`, `connector_requests` | `[РЕАЛИЗОВАНО, НЕ ПРОВЕРЕНО]` | migration 010 and APIs coded; no DB integration run yet |
| Admin UI | отсутствует | `[ЗАПЛАНИРОВАНО]` | roadmap 0.8.5 |
| Incremental normalization/sync | отсутствует | `[ЗАПЛАНИРОВАНО]` | current imports are full-file/full-sync |
| Worker job types PRICE_SYNC/STOCK_SYNC/CONNECTION_CHECK | schema declarations | `[НЕ РЕАЛИЗОВАНО]` | Worker rejects unsupported types; only FULL_SYNC confirmed |
| Production deployment | отсутствует | `[НЕ ПРОВЕРЕНО]` | no Timeweb VPS deployment |
| Backup/restore/load testing | not evidenced | `[ЗАПЛАНИРОВАНО]` | roadmap 0.9.5 |

## Сводка

Реализованное ядро 0.7.0.3 прошло пользовательский Docker/PostgreSQL integration прогон. Это не означает готовность продукта к эксплуатации: admin UI, production deployment, incremental flows и отдельные job types остаются вне реализации. Connector/Publisher 0.7.1-dev реализованы частично, но ещё не подтверждены интеграционным прогоном.


## Требования Baseline 2.9 к Publisher (реализованы в коде 0.7.1-dev, runtime verification pending)

- Фильтр наличия через выбранное предложение с учётом приоритетов поставщиков и доступности заказа.
- Единый справочник `master_categories`; `supplier_category_mappings` сопоставляет категории поставщиков с общей таксономией; прямые назначения хранятся в `master_product_categories`.
- Управляемый allow-list категорий для публикации.
- Расчёт «Цена по запросу» только после допуска позиции к публикации.
- Диагностика причин исключения из витрины.

Кодовый слой Publisher добавлен в 0.7.1-dev. До Docker/PostgreSQL integration прогона и реальной проверки Creatium не переводить в `[ПРОВЕРЕНО]`.
