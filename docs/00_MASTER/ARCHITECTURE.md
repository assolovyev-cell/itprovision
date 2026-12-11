# Архитектура ITProvision

**Версия:** 1.3 (baseline, сверено с кодом 0.6.3.7) · **Дата:** 2026-12-06

## 1. Принципы

1. **Модульность.** Поставщик, импорт, сопоставление, цены, остатки, публикация — независимые части с явными контрактами.
2. **Единая очередь в PostgreSQL.** Без отдельного брокера сообщений: меньше движущихся частей на VPS, транзакционная согласованность с каталогом.
3. **Идемпотентность.** Повтор задания не приводит к двойному применению данных; у ключа `idempotency_key` и `ON CONFLICT DO NOTHING`.
4. **Безопасная запись.** Пакет от поставщика валидируется до открытия транзакции; ошибка откатывает импорт целиком.
5. **Наблюдаемость.** Задание имеет прослеживаемый жизненный цикл: `pending → running → success / retry_wait / failed / cancelled`, с `attempts`, `error_message`, `lease_until`, `heartbeat_at` и корреляцией с `supplier_sync_runs.sync_job_id`.

## 2. Компоненты (фактически в коде)

| Компонент | Файлы | Назначение |
|---|---|---|
| HTTP API | `api.py`, `api_core.py`, `api_service.py` | Управление поставщиками, заданиями, каталогом и мониторингом |
| Scheduler | `scheduler_service.py`, `schedule_utils.py` | Создание заданий по расписанию |
| Queue | таблица `sync_jobs` | Очередь заданий |
| Worker | `worker.py` | Исполнитель заданий |
| Supplier Adapters | `supplier_contract.py`, `ocs_adapter.py`, `adapters/test_supplier.py` | Подключение поставщиков |
| OCS Client | `ocs_client.py` | HTTP-клиент OCS с лимитом и повторами |
| Import | `importer.py`, `run_import.py` | Транзакционный pipeline импорта |
| Matching | `matching.py`, `run_matching.py` | Сопоставление с master-каталогом |
| Pricing | `pricing.py`, `run_pricing.py` | Выбор поставщика и расчёт розничной цены |
| Supplier Registry | `supplier_registry.py`, `supplier_validation.py` | Управление поставщиками |
| Миграции | `db.py`, `migrations/*.sql` | Версионирование схемы |
| Publisher | `creatium_connector.py`, `master_categories`, `supplier_category_mappings`, `connector_requests` | **код 0.7.1-dev добавлен**, PostgreSQL integration pending |
| Admin Panel | — | **отсутствует**, релиз 0.8.5 |
| Легаси | `sync.py` | OCS → SQLite → JSON, вне архитектуры PostgreSQL (ADR-014) |

## 3. Поток данных

```
Scheduler (APScheduler, advisory-lock лидера)
   └─ выборка просроченных расписаний FOR UPDATE SKIP LOCKED
      └─ INSERT sync_jobs (FULL_SYNC, ключ идемпотентности = поставщик+тип+слот)
         └─ Worker: захват FOR UPDATE SKIP LOCKED → running, attempts+1, lease 90 с
            └─ heartbeat в отдельном потоке
               └─ import_supplier(adapter, city)
                  ├─ get_categories(), get_offers() — полный пакет
                  ├─ валидация пакета ДО транзакции
                  └─ транзакция: категории, товары, предложения, цены, остатки, история
                     └─ supplier_sync_runs.sync_job_id → sync_jobs.id
                        └─ success / retry_wait (backoff) / failed
```

## 4. Транзакционные границы

- Получение и валидация данных — **вне** транзакции: медленный HTTP не держит блокировки БД.
- Запись пакета — **одна транзакция** на весь импорт: частичное применение невозможно.
- Ошибка импорта → откат транзакции, затем best-effort запись в `supplier_sync_runs` со статусом `failed` в отдельной транзакции.
- История цен и остатков пишется в той же транзакции, что и текущие значения.

## 5. Отказоустойчивость

| Сбой | Реакция |
|---|---|
| Сеть, HTTP 429, 5xx | Повтор с экспоненциальной задержкой до 3600 с |
| HTTP 4xx (401, 403, 404) | Без повтора, задание `failed` |
| Ошибка конфигурации (`ValueError`) | Без повтора |
| Падение Worker | Задание возвращается в очередь после истечения lease 90 с |
| Исчерпаны попытки | Статус `failed`, текст ошибки в `error_message` |
| Пустой или неполный пакет | Транзакция откатывается, прежние данные сохраняются |
| Отключение поставщика | Ожидающие задания переводятся в `cancelled`; выполняющееся не прерывается |
| Повреждение реестра миграций | Миграция применяется повторно и восстанавливает объекты |
| Конкурентный старт | Advisory-lock миграций сериализует DDL |

## 6. Модель данных (кратко)

`suppliers` → `supplier_connections`, `supplier_sync_settings` → `supplier_categories`, `supplier_products` → `master_products` → `supplier_offers` → `supplier_offer_prices`, `supplier_offer_stocks` (+ история), `supplier_product_content`.

Решения сопоставления — `product_match_decisions` и `product_match_events`. Цены — `pricing_rules`, `master_product_prices`, `pricing_calculations`, `master_product_price_history`. Очередь — `sync_jobs`, состояние планировщика — `sync_scheduler_state`. Полное описание — `docs/02_DATABASE/DATABASE_SCHEMA.md`.

## 7. Развёртывание

`compose.yaml`, профили:

| Профиль | Сервисы |
|---|---|
| `app` | `itprovision` (ручной импорт), `scheduler`, `worker` |
| `test` | `itprovision-tests` — отдельная БД `itprovision_test` |
| всегда | `postgres` (16-alpine, healthcheck, volume), `mock-ocs` |

Сеть `itprovision-internal` — с флагом `internal: true`, порты наружу не публикуются. Тестовый сценарий использует mock OCS и тестовый токен; для продакшена нужны отдельный override, реальные реквизиты и закрытый пароль.

## 8. Безопасность

- Секреты — только по ссылке `env:` или `file:` (ADR-018); открытые значения не принимаются. В продакшене — файлы Docker/Compose secrets в `/run/secrets`.
- `verify_tls` настраивается на подключении; отключение не рекомендуется для продакшена.
- PostgreSQL без опубликованных портов, сеть изолирована.
- Пароль БД в compose имеет значение по умолчанию `itprovision_test_only` — для продакшена обязателен override.

## 9. Кодировки и локали

Единая кодировка UTF-8 без BOM зафиксирована в ADR-016 и подробно описана в `docs/08_STANDARDS/ENCODING_STANDARD.md`.

- Образы: `LANG=C.UTF-8`, `LC_ALL=C.UTF-8`, `PYTHONUTF8=1`, `PYTHONIOENCODING=utf-8`.
- PostgreSQL: кластер в UTF-8, `POSTGRES_INITDB_ARGS` с `--encoding=UTF8`; локаль не меняется.
- Имена файлов и ZIP-архивы: только UTF-8, у записей архива выставляется флаг 0x800.
- Перед выпуском: `python tools_check_encoding.py` — ненулевой код возврата блокирует релиз.

## 10. Целевая архитектура

### Контур публикации (Baseline 2.9; код 0.7.1-dev добавлен, runtime verification pending)

`master catalog → offer selection by supplier priority/orderability → positive available stock check → admin-selected category filter → storefront price / request-price determination → Creatium read-only API`

Публикация является отдельной проекцией каталога, а не прямой выдачей всех `master_products`. Статус «Цена по запросу» определяется только после допуска позиции к публикации. Остаток у произвольного поставщика сам по себе не даёт права на публикацию: учитываются выбранное предложение, приоритеты и доступность заказа.


Схема ниже описывает целевое состояние системы. Она приложена как изображение `docs/00_MASTER/images/architecture-target.png`, исходник — mermaid.

`@mermaid
flowchart TB
    API["FastAPI — API управления"]
    SCH["Scheduler — расписание"]
    DB[(PostgreSQL 16)]
    MAT[Matching]
    W1[Sync Worker]
    W2[Sync Worker]
    PRI[Pricing]
    AD[SupplierAdapter]
    LOG["Журнал и мониторинг"]
    OCS["OCS API"]
    IMP[Importer]

    API --> DB
    SCH --> DB
    DB --> MAT
    DB --> W1
    DB --> W2
    MAT --> PRI
    W1 --> AD
    W2 --> AD
    W1 --> LOG
    W2 --> LOG
    AD --> OCS
    AD --> LOG
    SCH --> IMP
`@

### Сверка с фактическим кодом (0.6.3.7)

| Элемент схемы | Фактическое состояние | Релиз |
|---|---|---|
| FastAPI — API управления | реализован: `api.py`, служба `api` в Compose, роли admin/operator, OpenAPI | 0.6.4 |
| PostgreSQL 16 | `postgres:16-alpine`, 21 таблица, 7 миграций | 0.3.0…0.6.3.7 |
| Scheduler — расписание | APScheduler 3.11, отдельная служба, advisory-lock лидера | 0.6.2 |
| Sync Worker (на схеме два) | отдельная служба: lease 90 с, heartbeat, `SKIP LOCKED`. Два экземпляра допустимы, но R3 держит один активный job на поставщика | 0.6.3 |
| Importer | `importer.py` — шаг внутри задания Worker, не отдельная служба; на схеме Scheduler обращается к нему напрямую | 0.4.0 |
| Matching | `matching.py`, вызывается внутри Worker: пороги 0.98/0.85, GTIN | 0.4.0 |
| Pricing | `pricing.py`, вызывается внутри Worker: score 50/25/15/10, `must_keep_rrc` | 0.5.0 |
| SupplierAdapter | контракт `supplier_contract.py`, реализация `ocs_adapter.py`; внутри Worker | 0.6.3.3 |
| OCS API | внешний поставщик; stdlib-клиент с лимитом, повторами и бюджетом времени | 0.6.3.3 / 0.6.3.6 |
| Журнал и мониторинг | журнал реализован: `sync_jobs`, `supplier_sync_runs`, история цен и остатков. Мониторинг — только логи служб, панель не начата | 0.6.3 / 0.8.5 |

Расхождения с кодом осознанные: на схеме Matching, Pricing и Importer показаны отдельными блоками с прямыми подключениями к базе, а в текущей реализации это последовательные шаги одного задания Worker. Схема — цель, фактическое состояние описано в разделах 2–7.

## 11. Открытые вопросы

- Исследование API Creatium завершено, контракт pull/read-only зафиксирован в ADR-021; код 0.7.1-dev добавлен; в кабинете остаётся проверить headers, интервал опроса, лимиты и поведение при недоступности источника.
- Реализация `vault:` — исключена из контракта (ADR-018): коннектор secret-manager не разворачивается, секреты поставляются файлами или переменными окружения.
- Политика ретенции append-only таблиц — к 0.9.5.
- Возможность снять ограничение «один активный job на поставщика» — при росте нагрузки.
