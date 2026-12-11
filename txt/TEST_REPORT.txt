# Отчёт о тестировании

**Версия документа:** 2.7 · **Дата подтверждающего прогона:** 2026-12-06
**Проверенный пакет:** `ITProvision_0.7.0.3_Release`
**Среда:** Windows / Docker Desktop, Docker Compose, Python 3.12 slim, PostgreSQL test DB `itprovision_test`.

## 1. Сборка тестового образа

Команда:

```powershell
docker compose --profile test build --no-cache itprovision-tests
```

Результат: **успешно**, образ `app-itprovision-tests:latest` собран; время сборки около 124 секунд.

## 2. Модульные тесты

Команда:

```powershell
docker compose --profile test run --rm itprovision-tests
```

Результат: `Ran 133 tests in 1.221s` → **OK (133/133)**.

Покрытые группы: SupplierAdapter/OCS mapping, API core (roles, token, password, pagination, rate limiter, secret masking), currency rates, file price adapter, matching, normalizer, price sources, pricing, risk controls, secret contract, supplier registry, Worker retry/secret behavior.

## 3. PostgreSQL integration

- Подняты `mock-ocs` и `postgres`, оба healthy.
- Использована изолированная БД `itprovision_test`.
- `migrate()` выполнен дважды — OK, повторное применение без ошибок.
- Искусственный drift схемы обнаружен и исправлен: миграции 005 и 006 восстановлены.
- Supplier registry, secret reference (`env:`/`file:`; `vault:` отклоняется), interval schedule и disable safety — OK.
- Scheduler: enqueue due job, idempotency, next-run advancement, heartbeat — OK.
- Worker: ручной `FULL_SYNC` выполнен; OCS импортировал 140/140 товаров/предложений.
- Повторный импорт без дублей, Demo adapter и partial response safety — OK.
- Matching: 143 master products; cross-supplier MPN+brand auto-match; name-only направляется на review; ручное подтверждение; защита от same-supplier duplicate — OK.
- Pricing: иерархия правил, best offer across suppliers, RRC floor, price history, stale price preservation — OK.
- HTTP API: auth, роли, CRUD suppliers, secret masking, connection PATCH, schedule GET/PUT, matching/pricing endpoints, sync job idempotency (409), jobs/cancel, monitoring, OpenAPI — OK.
- File prices parsed: 3Logic 8224, H3C 109, servers_stock 18, SoftTroni 2216.
- SoftTroni FULL_SYNC: 2216 товаров; цены в RUB; partial parsing: 57 skipped; 962 conversions отражены в журнале.
- Финальный маркер: **`ВСЕ POSTGRESQL ИНТЕГРАЦИОННЫЕ ТЕСТЫ ПРОЙДЕНЫ`**.

## 4. Счётчики тестовой БД после сценария

| Таблица | Значение |
|---|---:|
| suppliers | 8 |
| supplier_categories | 16 |
| master_products | 143 |
| supplier_products | 2363 |
| supplier_offers | 2360 |
| supplier_offer_prices | 5158 |
| supplier_offer_stocks | 4124 |
| supplier_sync_runs | 6 |
| product_match_decisions / product_match_events | 147 / 147 |
| pricing_rules | 1 |
| pricing_calculations | 134 |
| master_product_prices | 131 |
| master_product_price_history | 133 |
| supplier_connections | 1 |
| supplier_sync_settings | 8 |
| sync_jobs | 3 |
| sync_scheduler_state | 1 |

Счётчики относятся к тестовой БД после интеграционного сценария, не к production-каталогу.

## 5. Предупреждения и ограничения

- Выведено `StarletteDeprecationWarning`: использование `httpx` с `starlette.testclient` объявлено deprecated. Это предупреждение, тесты завершились `OK`; обновление тестовой зависимости следует запланировать отдельно.
- Этот отчёт основан на пользовательском Docker Desktop логе. Независимый повтор Docker-прогона в среде подготовки документации не выполнялся.
- Тесты не проверяют реальное подключение к кабинету Creatium, реальную тарификацию, периодичность опроса, production VPS, reverse proxy/TLS, backup/restore и нагрузку.

## 6. Итог

Релиз **0.7.0.3 считается подтверждённым** в тестовом контуре. Он не является production-релизом. Следующий этап — завершить проверку кодовой ветки 0.7.1-dev: Docker/PostgreSQL integration, затем подключение API-таблиц в кабинете Creatium.


## ITProvision 0.7.1-dev — подготовительная проверка

| Проверка | Результат | Примечание |
|---|---|---|
| `tests/test_creatium_connector.py` | `[OK]` 14/14 | контракт, фильтры, сортировка, пагинация, лимит, HMAC/token, fallback request-price по приоритету |
| `py_compile` | `[OK]` | `api.py`, `creatium_connector.py`, `db.py`, `tests/postgres_integration.py` |
| Остальные доступные unit-модули | `[OK]` | запущены по отдельности, кроме модуля supplier registry |
| `tests/test_supplier_registry.py` | `[BLOCKED]` | отсутствует зависимость APScheduler в среде подготовки |
| PostgreSQL integration | `[NOT RUN]` | отсутствует Docker runtime и psycopg |
| Реальный Creatium | `[NOT RUN]` | требуется тест из кабинета, подтверждение заголовков и HMAC возможностей |

В среде подготовки нет `docker`, `psycopg` и `apscheduler`; попытка установки зависимостей блокируется отсутствием сетевого доступа. Поэтому не заявлять прохождение полного набора тестов или применение миграции 010 к PostgreSQL.
