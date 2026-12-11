# Сверка: Documentation Baseline 1.0 ↔ фактический код 0.6.3.3

**Дата сверки:** 2026-12-06
**Архив кода:** `ITProvision_OCS_Docker_0.6.3.3.zip` (53 файла, ~3 650 строк Python + SQL)
**Метод:** сплошное чтение всех модулей, всех 6 миграций, README, CHANGELOG, отчёта 0.6.3.3; запуск unit-тестов в среде Linux.

## 1. Главное расхождение

| Пункт | Baseline 1.0 | Факт |
|---|---|---|
| Текущая версия | 0.6.2 | **0.6.3.3** (Worker + 3 bugfix-релиза) |
| Worker | `[ЗАПЛАНИРОВАНО]` | **Реализован и покрыт unit-тестами** |
| HTTP API | `[ЗАПЛАНИРОВАНО]` 0.6.4 | Не начат — по-прежнему следующий |

Baseline 1.0 описывал состояние по пересказу предыдущей ветки и ошибся в версии на одну мажорную ступень назад: Worker в коде уже есть.

## 2. Расхождения по модулям

| Модуль (baseline) | Ожидалось | Факт в коде | Статус после сверки |
|---|---|---|---|
| Supplier Adapter | отдельный модуль | `supplier_contract.py` (Protocol + dataclasses), `ocs_adapter.py`, `adapters/test_supplier.py` | `[ПРОВЕРЕНО]` — контракт соблюдён |
| Import Engine | отдельный модуль, 4 формата | `importer.py` — **только API поставщика**; Excel/CSV/XML не реализованы | `[НЕ ПРОВЕРЕНО]`, форматы не поддерживаются |
| Normalizer | отдельный модуль | **отдельного модуля нет**; нормализация — валидация в `importer.py` + типизация в `supplier_contract.py` | `[ЗАПЛАНИРОВАНО]` |
| Matching Engine | базовая версия | `matching.py`, пороги 0.98000 / 0.85000, ручное подтверждение | `[ПРОВЕРЕНО]` |
| Pricing Engine | базовая версия | `pricing.py`, 5 уровней правил, score 50/25/15/10, `must_keep_rrc` | `[ПРОВЕРЕНО]` |
| Inventory Engine | базовый импорт | остатки в `supplier_offer_stocks` + история; отдельного модуля нет | `[НЕ ПРОВЕРЕНО]` |
| Scheduler | отдельная служба | `scheduler_service.py` + `schedule_utils.py`, APScheduler 3.11.0 | `[ПРОВЕРЕНО]` частично (логика в БД) |
| PostgreSQL Queue | отдельный модуль | таблица `sync_jobs`; логика распределена между `worker.py` и `scheduler_service.py` | `[ПРОВЕРЕНО]` |
| Worker | не реализован | `worker.py`: lease, heartbeat, SKIP LOCKED, backoff | `[ПРОВЕРЕНО]` |
| Publisher | не реализован | не реализован | `[ЗАПЛАНИРОВАНО]` |
| Admin Panel | не реализована | не реализована | `[ЗАПЛАНИРОВАНО]` |
| HTTP API | не реализован | не реализован | `[ЗАПЛАНИРОВАНО]` |

## 3. Расхождения по схеме БД

Baseline 1.0 описывал **предполагаемую** схему (`product`, `supplier_offer`, `price`, `stock`, `job`, `job_attempt`, `price_rule`). Фактическая схема иная по именам и по составу:

| Baseline предполагал | Фактически в БД |
|---|---|
| `product` | `master_products` |
| `supplier_offer` | `supplier_offers` + `supplier_offer_prices` + `supplier_offer_stocks` |
| `price` / `price_history` | `supplier_offer_prices` / `supplier_price_history` |
| `stock` / `stock_history` | `supplier_offer_stocks` / `supplier_stock_history` |
| `price_rule` | `pricing_rules` (scope_type: global/supplier/category/brand/product) |
| `job` / `job_attempt` | `sync_jobs` (lease/heartbeat, без отдельной таблицы попыток) |
| `import_run` | `supplier_sync_runs` |
| `publish_log` | **отсутствует** — появится вместе с Publisher |
| `schedule` | `supplier_sync_settings` (настройка на поставщика) + `sync_scheduler_state` |
| — | `supplier_connections`, `supplier_categories`, `supplier_product_content`, `product_match_decisions`, `product_match_events`, `master_product_prices`, `pricing_calculations`, `master_product_price_history` |

Фактическая схема — 21 таблица, 6 версионированных SQL-миграций. Файл `DATABASE_SCHEMA.md` переписан по факту.

## 4. Расхождения по функциональным требованиям

| FR | Baseline | Факт |
|---|---|---|
| FR-2 форматы API/Excel/CSV/XML | заявлены | **только API** |
| FR-4 сопоставление | базовое | реализовано с порогами и ручным подтверждением |
| FR-12 инкрементальная синхронизация | заявлена | **не реализована**: Worker поддерживает только `FULL_SYNC` |
| FR-13 безопасное обновление | заявлено | реализовано **на уровне импорта**: полный пакет валидируется до открытия транзакции, при ошибке транзакция откатывается, прежние данные сохраняются |
| FR-14 история | заявлена | реализована для цен, остатков, решений сопоставления, запусков; **нет** журнала публикации |
| FR-8 параметры нагрузки | заявлены | частично: `max_parallel_jobs` жёстко = 1, `max_attempts`, `retry_backoff_seconds`, `job_timeout_seconds`; **нет** пауз между запросами и приоритетов поставщика в реестре (приоритет есть у задания) |

## 5. Что подтверждено запуском в этой среде

```
tests/test_worker.py            9 passed (+8 subtests)   — секреты env:/file:/vault:, политика повторов
tests/test_adapter.py           9 passed                  — преобразование payload OCS в контракт
tests/test_matching.py          5 passed                  — контрольная цифра GTIN, оценка кандидатов
tests/test_pricing.py           8 passed                  — наценки, округление, min-margin
tests/test_supplier_registry.py НЕ ЗАПУЩЕН               — нет apscheduler в среде (нет сети на PyPI)
PostgreSQL integration          НЕ ЗАПУЩЕН               — нет Docker/PostgreSQL в среде
```

Итого прогнано **31 unit-тест из 41** (проект заявляет 41/41 в 0.6.3.2).

## 6. Открытые риски, найденные при сверке

| # | Риск | Факт |
|---|---|---|
| R1 | Интеграционный тест зависает | 0.6.3.3 — **диагностический** фикс; первопричина не подтверждена, релиз автором не считается полностью проверенным |
| R2 | `vault:`-ссылки на секреты | принимаются в реестре, но Worker их отклоняет: коннектор secret-manager не реализован |
| R3 | Параллелизм на поставщика | `max_parallel_jobs SMALLINT CHECK (max_parallel_jobs = 1)` — жёстко один активный job на поставщика |
| R4 | Тайм-аут задания | `job_timeout_seconds` ограничивает HTTP-запрос OCS, а не весь многошаговый импорт |
| R5 | Compose использует mock OCS | `OCS_BASE_URL=http://mock-ocs:8099`, токен `test-token` — реальные реквизиты не подставлены |
| R6 | Тестовый пароль БД в compose | `POSTGRES_PASSWORD:-itprovision_test_only` — значение по умолчанию, для продакшена обязателен override |
| R7 | Имена файлов отчётов повреждены | **Закрыт в 0.6.3.5**: имена восстановлены, ZIP пересобирается с UTF-8-флагом, принят ADR-016 | `ITProvision_0.3.0_╨₧╤é╤ç╨╡╤é.txt` — cp1251, прочитан как latin-1 |
| R8 | Легаси-код в репозитории | `sync.py` (25 КБ) — старый конвейер OCS→SQLite→JSON. **Закрыт в 0.6.3.6**: вынесен в `legacy/`, исключён из образа |
| R9 | Git-история отсутствует | **Закрыт в 0.6.3.6**: репозиторий инициализирован, история релизов восстановлена коммитами и тегами, добавлены ADR-017 и Git-workflow |

## 7. Принятые решения по итогам сверки

В реестр ADR добавлены ADR-011…ADR-015 (см. `docs/01_DECISIONS/ARCHITECTURE_DECISIONS.md`): очередь на lease/heartbeat вместо тайм-аута, разделение `master_products` и `supplier_products`, изоляция тестовой БД, статус `sync.py` как легаси, `vault:` как отложенная задача.

## 8. Следующий шаг

Версия **0.6.4 — HTTP API**. План — `docs/00_MASTER/DEV_PLAN_0.6.4.md`. Требования к API выводятся из уже готовых операций `supplier_registry.py`, `worker.enqueue_manual_job()`, `matching.run_matching()`, `pricing.run_pricing()`.
