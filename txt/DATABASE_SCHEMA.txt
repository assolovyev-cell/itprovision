# Схема базы данных PostgreSQL

**Версия:** 1.4 (0.7.1-dev; migration 010 добавлена, PostgreSQL runtime verification ожидается) · **Дата:** 2026-12-06

## Статус

Документ переписан по факту: прочитаны все 6 миграций в `migrations/`. Имена таблиц, столбцов, ограничений и индексов соответствуют коду. PostgreSQL выполняет две роли: хранилище каталога и очередь заданий (ADR-007).

## 1. Карта таблиц

| Таблица | Назначение |
|---|---|
| `suppliers` | Поставщики, адаптер, окружение, конфигурация, надёжность, приоритет, операционный статус |
| `supplier_categories` | Дерево категорий конкретного поставщика |
| `master_categories` | Единый справочник категорий ITProvision для витрины |
| `master_product_categories` | Ручное назначение master-товара одной или нескольким общим категориям |
| `supplier_category_mappings` | Сопоставление категории конкретного поставщика с общей категорией ITProvision |
| `publisher_settings` | Включение Publisher и валюта витрины |
| `connector_requests` | Журнал запросов Creatium без хранения секретов/тела запроса |
| `supplier_connections` | Подключение: URL, тип авторизации, ссылка на секрет, тайм-аут, TLS |
| `supplier_sync_settings` | Настройки расписания и политики повторов поставщика |
| `master_products` | Канонический товар ITProvision |
| `supplier_products` | Исходные товары поставщика, ссылка на master |
| `supplier_offers` | Предложение поставщика для города отгрузки |
| `supplier_offer_prices` | Текущие цены по типам и валютам |
| `supplier_price_history` | Append-only история цен |
| `supplier_offer_stocks` | Текущие складские данные |
| `supplier_stock_history` | Append-only история остатков |
| `supplier_product_content` | Характеристики и изображения |
| `supplier_sync_runs` | Журнал запусков синхронизации |
| `product_match_decisions` | Текущее решение сопоставления |
| `product_match_events` | Append-only история решений |
| `pricing_rules` | Иерархические правила ценообразования |
| `master_product_prices` | Текущая розничная цена и статус |
| `pricing_calculations` | Объяснение выбора поставщика и расчёта |
| `master_product_price_history` | История розничных цен |
| `sync_jobs` | **Очередь заданий** |
| `sync_scheduler_state` | Heartbeat и состояние планировщика |
| `schema_migrations` | Реестр применённых миграций |

## 2. Поставщики и подключения

### `suppliers`

| Столбец | Тип | Назначение |
|---|---|---|
| id | BIGSERIAL PK | |
| code | TEXT UNIQUE | Код поставщика (`^[a-z][a-z0-9_-]{1,63}$`) |
| name | TEXT | Наименование |
| adapter_code | TEXT | Код адаптера (`ocs`, `demo`) |
| environment | TEXT CHECK | `test` / `production` |
| is_active | BOOLEAN | Флаг активности, сохранён для совместимости с расчётом цен 0.5.0 |
| operational_status | TEXT CHECK | `active` / `disabled` / `error` / `blocked` (добавлен 0.6.1) |
| config | JSONB | Произвольная конфигурация |
| freshness_policy | JSONB | TTL свежести цены и остатков |
| reliability_score | NUMERIC(6,5) CHECK 0..1 | Надёжность, вес 10% в score |
| priority | INTEGER | Приоритет поставщика |
| created_at / updated_at | TIMESTAMPTZ | |

### `supplier_connections`

`supplier_id` PK · `base_url` · `auth_type` CHECK (`none`/`api_key`/`bearer`/`basic`) · `secret_ref` · `timeout_seconds` CHECK 1..600 (по умолчанию 30) · `verify_tls` BOOLEAN (по умолчанию TRUE) · `extra_config` JSONB.

Ограничение: при `auth_type <> 'none'` поле `secret_ref` обязательно. **Открытые секреты не принимаются** — только ссылки `env:` и `file:` (ADR-018). С 0.6.3.7 действует ограничение схемы `supplier_connections_secret_ref_contract` (миграция 007): `secret_ref IS NULL OR secret_ref LIKE 'env:%' OR secret_ref LIKE 'file:%'`.

### `supplier_sync_settings`

`supplier_id` PK · `schedule_mode` CHECK (`MANUAL`/`INTERVAL`/`CRON`) · `interval_minutes` · `cron_expression` · `timezone` (IANA, по умолчанию UTC) · `next_run_at` · `last_scheduled_at` · `max_parallel_jobs` SMALLINT **CHECK = 1** · `job_timeout_seconds` CHECK 30..86400 · `max_attempts` CHECK 1..10 · `retry_backoff_seconds` CHECK 1..3600 · `enabled`.

CHECK-условия режима: MANUAL — без интервала и cron; INTERVAL — `interval_minutes` 5..10080; CRON — непустое выражение. Триггер `trg_supplier_sync_settings_default` создаёт MANUAL-настройку для каждого нового поставщика.

Индекс `ix_supplier_sync_settings_due (enabled, next_run_at) WHERE enabled AND schedule_mode <> 'MANUAL'` — выборка просроченных расписаний.

## 3. Каталог

### `master_products`

`gtin` · `brand` · `model` · `mpn` · `canonical_name` + нормализованные двойники `normalized_gtin`, `normalized_brand`, `normalized_model`, `normalized_mpn` (миграция 002).

Индексы: `ix_master_products_gtin`, `ix_master_products_brand_model`, `ix_master_products_normalized_gtin`, `ix_master_products_normalized_mpn`, `ix_master_products_normalized_brand_model`.

### `supplier_products`

Ключевые поля: `supplier_id`, `master_product_id` (nullable, ON DELETE SET NULL), `external_id`, `mpn`, `brand`, `name`, `localized_name`, `product_name`, `gtin`, `category_external_id`, `condition`, `warranty`, `vat_percent`, `country_code`, `catalog_path` JSONB, габариты и вес, `units`, `is_active`, `source_payload` JSONB.

`UNIQUE (supplier_id, external_id)` — повторный импорт обновляет карточку, а не плодит дубли.

### `supplier_offers`

`supplier_product_id` · `shipment_city` · `available_for_order` · `min_order_quantity` · `multiplicity` · `must_keep_rrc` · `discount_b2b` · `last_seen_at` · `lead_time_days` (добавлен 0.5.0). `UNIQUE (supplier_product_id, shipment_city)`.

### `supplier_offer_prices` / `supplier_price_history`

Цены разделены по типам (`price_type`) и валютам (`currency CHAR(3)`), `UNIQUE (offer_id, price_type)` в текущей таблице, `CHECK (amount IS NULL OR amount >= 0)`. История — append-only, индекс по `(offer_id, observed_at DESC)`.

### `supplier_offer_stocks` / `supplier_stock_history`

`location_id` · `location_type` · `description` · `quantity` · `quantity_is_lower_bound` · `can_reserve` · даты отгрузки/прибытия/доставки. `UNIQUE (offer_id, location_id)`, `CHECK (quantity IS NULL OR quantity >= 0)`.

**Инвариант:** неизвестный остаток не превращается в ноль — если складской записи нет, строка остатка не создаётся.

## 4. Сопоставление

`product_match_decisions`: `supplier_product_id` UNIQUE · `master_product_id` · `status` CHECK (`new_master`/`auto_matched`/`review`/`manual`/`unmatched`) · `confidence` NUMERIC(6,5) 0..1 · `method` · `features` JSONB · `algorithm_version` · `explanation` · `decided_by`.

`product_match_events` — append-only журнал всех решений.

Пороги алгоритма 0.4.0: авто ≥ 0.98000; ручная проверка 0.85000–0.97999; ниже — создаётся отдельная master-карточка.

## 5. Ценообразование

`pricing_rules`: `scope_type` CHECK (`global`/`supplier`/`category`/`brand`/`product`) · `scope_key` · `currency` · `markup_percent` · `fixed_markup` · `min_margin_percent` (< 100) · `rounding_mode` CHECK (`ceil`/`nearest`/`floor`) · `rounding_step` > 0 · `min_price` · `max_price` · `priority` · `is_active` · `valid_from` / `valid_until`.

`master_product_prices`: `master_product_id` + `currency` UNIQUE · `retail_price` CHECK > 0 · `status` CHECK (`active`/`needs_update`) · `selected_offer_id` · `selected_supplier_id` · `calculation_id`.

`pricing_calculations`: `status` CHECK (`calculated`/`needs_update`/`skipped`) · `procurement_price` · `retail_price` · `rule_id` · `score` · `score_breakdown` JSONB · `explanation` JSONB.

## 6. Очередь и планировщик

### `sync_jobs`

| Столбец | Тип | Назначение |
|---|---|---|
| id | UUID PK | |
| supplier_id | BIGINT FK ON DELETE RESTRICT | |
| job_type | TEXT CHECK | `FULL_SYNC` / `PRICE_SYNC` / `STOCK_SYNC` / `CONNECTION_CHECK` |
| status | TEXT CHECK | `pending` / `running` / `retry_wait` / `success` / `failed` / `cancelled` |
| trigger_source | TEXT CHECK | `manual` / `schedule` / `api` / `system` |
| priority | INTEGER | |
| scheduled_at / run_after | TIMESTAMPTZ | |
| started_at / finished_at | TIMESTAMPTZ | |
| attempts / max_attempts | INTEGER | CHECK 0.. / 1..10 |
| job_timeout_seconds | INTEGER | |
| locked_by | TEXT | Идентификатор Worker |
| lease_until | TIMESTAMPTZ | **Окончание аренды — 90 секунд** |
| heartbeat_at | TIMESTAMPTZ | Продление аренды |
| idempotency_key | TEXT UNIQUE | Ключ идемпотентности |
| error_message | TEXT | |

Частичные уникальные индексы:

- `uq_sync_jobs_one_active_per_supplier` — не более одного активного задания (`pending`/`running`/`retry_wait`) на поставщика;
- `ix_sync_jobs_ready (status, run_after, priority, created_at)` — выборка готовых заданий;
- `ix_sync_jobs_supplier_history (supplier_id, created_at DESC)`.

Отдельной таблицы попыток нет: история попыток хранится в `attempts` + `error_message`, а результат импорта — в `supplier_sync_runs`.

### `sync_scheduler_state`

`component` PK · `instance_id` · `heartbeat_at` · `status` · `last_error`.

## 7. Журнал синхронизации

`supplier_sync_runs`: `supplier_id` · `status` CHECK (`running`/`success`/`failed`) · `started_at`/`finished_at` · `categories_count`/`products_count`/`offers_count` · `error` · `is_complete` · **`sync_job_id` UUID FK → `sync_jobs`** (миграция 006, корреляция задания и запуска импорта).

## 8. Журнал публикации

`publish_log` **отсутствует** — таблица появится вместе с модулем Publisher (0.7.1).

## 9. Ретенция

Append-only таблицы (`supplier_price_history`, `supplier_stock_history`, `product_match_events`, `master_product_price_history`, `pricing_calculations`, `supplier_sync_runs`) растут с частотой загрузок. Политика ретенции не определена — открытый вопрос к 0.9.5.

## 10. Миграции

`schema_migrations` (version PK, applied_at). Применение — только из `db.migrate()`. Специальная логика: для `005` проверяется наличие `sync_jobs` и `sync_scheduler_state`, для `006` — колонки `sync_job_id` и индекса `ix_supplier_sync_runs_sync_job`; при расхождении идемпотентная миграция применяется повторно (восстановление после потери объекта). Подробнее — `MIGRATIONS_HISTORY.md`.
## 11. Служебные таблицы HTTP API

### `api_users`

| Колонка | Тип | Ограничение | Назначение |
|---|---|---|---|
| `id` | BIGSERIAL | PK | идентификатор |
| `username` | TEXT | UNIQUE, NOT NULL | логин |
| `password_hash` | TEXT | NOT NULL | PBKDF2-хеш пароля; открытый пароль не хранится |
| `role` | TEXT | CHECK (admin/operator), NOT NULL | права пользователя |
| `is_active` | BOOLEAN | NOT NULL | отзыв доступа без удаления строки |
| `created_at` / `updated_at` | TIMESTAMPTZ | NOT NULL | служебные метки |
| `last_login_at` | TIMESTAMPTZ | — | время последнего успешного входа |

Таблица добавлена миграцией 008 в релизе 0.6.4. Токены сессий в базе не хранятся: подписанный токен проверяется по подписи и по `is_active` пользователя.


## 12. Publisher и Creatium (миграция 010)

### `master_categories`

Единая таксономия ITProvision, независимая от `supplier_categories`: `id`, уникальный `code`, `name`, `parent_id`, `description`, `is_active`, `publish_enabled`, `sort_order`, timestamps. Только активные категории с `publish_enabled=true` допускают назначенные товары в витрину.

### `master_product_categories`

Ручная связь many-to-many: `master_product_id`, `category_id`, `assigned_at`, `assigned_by`; составной PK `(master_product_id, category_id)`. Один master-товар может быть отнесён к нескольким общим категориям.

### `supplier_category_mappings`

Маппинг `(supplier_id, supplier_category_external_id)` → `master_category_id`; `is_active`, `updated_at`, `updated_by`. Составной FK ссылается на `(supplier_id, external_id)` в `supplier_categories`; при удалении исходной категории маппинг удаляется каскадно. Несколько категорий разных поставщиков могут вести в одну master-категорию. Publisher объединяет активные маппинги с ручными назначениями `master_product_categories`.

### `publisher_settings`

Одна строка (`id=1`): `enabled` по умолчанию false, `currency CHAR(3)` по умолчанию RUB, `updated_at`, `updated_by`. При выключенном Publisher все datasets возвращают пустую выборку.

### `connector_requests`

Журнал `dataset`, `status_code`, `row_count`, `request_bytes`, `response_bytes`, `duration_ms`, `error_code`, `created_at`. Не хранит токен, HMAC, headers или исходное тело запроса.

Миграция `010_publisher_creatium.sql` идемпотентна. `db.migrate()` дополнен проверкой наличия четырёх объектов миграции 010 для восстановления при schema drift.
