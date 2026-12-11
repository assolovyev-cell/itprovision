# История миграций

**Версия:** 1.3 (код 0.7.1-dev; миграция 010 добавлена, runtime check ожидается) · **Дата:** 2026-12-06

## Фактические миграции

| Файл | Версия | Содержание |
|---|---|---|
| `001_initial_schema.sql` | 0.3.0 | Поставщики, категории, master_products, supplier_products, offers, текущие цены и остатки, история цен/остатков, контент, журнал запусков |
| `002_product_matching.sql` | 0.4.0 | `gtin` у карточки поставщика, нормализованные идентификаторы master, `product_match_decisions`, `product_match_events` |
| `003_pricing.sql` | 0.5.0 | `pricing_rules`, `master_product_prices`, `pricing_calculations`, `master_product_price_history`, `reliability_score`, `priority`, `lead_time_days` |
| `004_supplier_registry.sql` | 0.6.1 | `operational_status`, `supplier_connections`, `supplier_sync_settings`, триггер создания MANUAL-настройки |
| `005_scheduler_queue.sql` | 0.6.2 | `sync_jobs`, `sync_scheduler_state`, частичные уникальные индексы |
| `006_worker_execution.sql` | 0.6.3 | `supplier_sync_runs.sync_job_id` + индекс корреляции |
| `007_secret_ref_contract.sql` | 0.6.3.7 | Ограничение `supplier_connections_secret_ref_contract`: ссылка на секрет только `env:` или `file:` (ADR-018) |
| `008_api_users.sql` | 0.6.4 | `api_users` — пользователи HTTP API: логин, хеш пароля, роль admin/operator, активность |
| `009_file_price_sources.sql` | 0.7.0 | `price_file_imports` и `currency_rates` — журнал импорта файловых прайсов и кэш валют |
| `010_publisher_creatium.sql` | 0.7.1-dev | `master_categories`, `master_product_categories`, `supplier_category_mappings`, `publisher_settings`, `connector_requests` — единые категории, правила публикации и журнал Creatium |

## Механизм применения

`db.migrate()`:

1. `SET LOCAL lock_timeout = 10s`, `statement_timeout = 60s`, `application_name = itprovision-migrations`.
2. Advisory-lock `pg_advisory_xact_lock(7310622030)` — сериализация DDL между процессами API, Worker, CLI и тестов.
3. Создание `schema_migrations` при отсутствии.
4. Для каждой миграции: сверка реестра **и** наличия объектов схемы; при расхождении — повторное применение идемпотентного SQL.
5. Все SQL-файлы используют `IF NOT EXISTS` / `CREATE OR REPLACE` и безопасны для повторного применения.

## Защита от потери объектов схемы

Добавлено в 0.6.3.2: наличие записи в `schema_migrations` **не** считается доказательством применения миграции. Для 005, 006 и 010 проверяется фактическое наличие объектов. Это лечит базу, у которой сохранился реестр, но потеряны таблицы очереди.

## Сериализация

Добавлено в 0.6.3.3: advisory-lock миграций — защита от одновременного DDL при параллельном старте Worker/CLI/тестов. Новых миграций схемы релиз не добавлял.

## Правила

1. Миграция — отдельный SQL-файл с номером; порядок применения — по имени файла.
2. Миграция должна быть идемпотентной: повторное применение допустимо.
3. Изменение схемы без миграции не допускается; `DATABASE_SCHEMA.md` обновляется в том же релизе.
4. Перед применением в продакшене — проверка на копии базы.

Миграция 010: `db.py` дополнен drift-check для пяти таблиц Publisher/Creatium. PostgreSQL применение и повторный запуск ожидают Docker integration test.
