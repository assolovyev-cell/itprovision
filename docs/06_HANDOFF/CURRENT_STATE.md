# Текущее состояние проекта — точка продолжения

> 2026-12-08: кандидат audit4-sec01, версия 0.7.1-dev. SEC-01 реализован в отдельной копии audit3; локальный retest PASS для доступных тестов; полный Docker/PostgreSQL NOT RUN. Реальные H3C/servers_stock разобраны. См. SEC01_CANDIDATE_NOTES.md. Ниже сохранена историческая информация. Production не утверждён.


**Версия документа:** 2.9 · **Дата:** 2026-12-06

## Точка старта

| Параметр | Значение |
|---|---|
| Базовый релиз | **0.7.0.3** |
| Текущая рабочая версия | **0.7.1-dev** |
| Последний подтверждённый релиз | **0.7.0.3** |
| Git branch/tag | `feature/creatium-publisher-0.7.1` / без release tag (base `v0.7.0.3`) |
| Base commit | `b95541fa058b6e587a63a66de34a146d03e5f7c3` |
| Миграции | 001–010; 010 добавлена в код, PostgreSQL применение не проверено |
| Тесты | Базовая линия 0.7.0.3 подтверждена пользователем; 14 новых connector unit tests пройдены локально; 0.7.1 PostgreSQL integration не запускался |
| Развёртывание | только локальный Docker Compose; production VPS не развёрнут |
| Следующая задача | Завершить тестирование и исправить дефекты 0.7.1-dev |
| Дефекты | D-01…D-07 закрыты в подтверждённой линии релизов |

## Что реализовано и подтверждено

- PostgreSQL схема, миграции и восстановление дрейфа 005/006.
- Supplier registry, секреты `env:`/`file:`, расписания.
- Scheduler, PostgreSQL queue, Worker; ручной `FULL_SYNC`.
- OCS import 140/140, повторный импорт без дублей, Demo adapter.
- Защита от неполного ответа поставщика.
- Matching: 143 master products в сценарии; MPN+brand auto-match, name-only review, ручное подтверждение, защита от дублей одного поставщика.
- Pricing: иерархия, выбор лучшего предложения, RRC floor, история и сохранение прежней цены при устаревших данных.
- HTTP API: авторизация, роли, CRUD поставщиков, подключения, расписания, запуск/отмена заданий, matching/pricing endpoints, журнал, мониторинг, OpenAPI.
- File price profiles: 3Logic 8224, H3C 109, servers_stock 18, SoftTroni 2216; SoftTroni import 2216 products, RUB prices, 57 skipped, 962 converted.
- Итоговый маркер: `ВСЕ POSTGRESQL ИНТЕГРАЦИОННЫЕ ТЕСТЫ ПРОЙДЕНЫ`.

## Что не реализовано / не проверено

- Кодовый слой Creatium connector и Publisher добавлен в 0.7.1-dev, но не прошёл PostgreSQL/Docker integration и реальный Creatium cabinet test.
- Нет панели управления.
- Нет инкрементальной нормализации/синхронизации.
- Worker поддерживает проверенный `FULL_SYNC`; `PRICE_SYNC`, `STOCK_SYNC`, `CONNECTION_CHECK` не реализованы.
- Нет production-развёртывания Timeweb, проверенного reverse proxy/TLS, backup/restore и нагрузочного тестирования.
- Реальные настройки курсов EUR/USD и тарифные ограничения Creatium требуют операционной проверки.

## Текущая разработка: ITProvision 0.7.1-dev

Реализованы: migration 010; единый справочник `master_categories`; сопоставление `supplier_category_mappings`; ручное назначение категорий товарам; API управления категориями и настройками Publisher; диагностика допуска; read-only Creatium connector datasets products/categories/product_properties; token auth и опциональный HMAC; request journal.

Публикация: требуется доступное для заказа предложение, свежий положительный доступный остаток, ограничения заказа соблюдены, и товар назначен хотя бы в одну активную категорию с `publish_enabled=true`. `request` вычисляется только после допуска. При наличии закупочной цены без актуальной retail price — `pending`, не `request`.

### Что проверено

- 14/14 новых unit-тестов коннектора.
- `py_compile` для изменённых Python-модулей и интеграционного сценария.
- Доступные unit-модули прошли по отдельности, кроме supplier registry, заблокированного отсутствием APScheduler.

### Что не проверено

- Миграция 010 и SQL-запросы на реальном PostgreSQL.
- Полный Docker unit/integration suite.
- HTTP endpoints через TestClient на БД.
- Подключение таблиц в кабинете Creatium, фактическая поддержка HMAC заголовка.
- Объёмные ограничения, частота запросов и тайм-ауты Creatium.

### Следующие действия

1. Запустить `docker compose --profile test build --no-cache itprovision-tests`.
2. Запустить `docker compose --profile test run --rm itprovision-tests`.
3. Исправить обнаруженные дефекты, не менять архитектуру без ADR.
4. Проверить `tools_check_encoding.py`, OpenAPI, migration replay/drift и повторяемость тестов.
5. Проверить реальный Creatium API import и заголовки авторизации.
6. После успешных проверок собрать release 0.7.1, CHANGELOG, отчёт, zip и Git tag.

## Известные риски

R3 — один активный job на поставщика; R13 — API request log пока stdout; R14 — TLS внешний reverse proxy; R15 — актуальность файловых прайсов; R16 — валютные курсы; R17 — объёмные/частотные лимиты, тайм-ауты и период опроса Creatium; условия тарифа API-импорта уже подтверждены. R18 — прежняя модель тарификации по строкам заменена подтверждённой фиксированной платой за API-таблицы; уточнить только фактические объёмные ограничения. Статусы и условия приёмки — `docs/09_RISKS/RISK_REGISTER.md`.

## Файлы для открытия в следующем рабочем сеансе

1. `ITPROVISION_MASTER.md`
2. `docs/06_HANDOFF/CURRENT_STATE.md`
3. `docs/05_RELEASES/RELEASE_STATUS.md`
4. `docs/05_RELEASES/TEST_REPORT.md`
5. `docs/00_MASTER/MODULE_READINESS.md`
6. `docs/01_DECISIONS/ARCHITECTURE_DECISIONS.md` (ADR-021)
7. `docs/04_INTEGRATIONS/CREATIUM.md`
8. `docs/00_MASTER/DEV_PLAN_0.7.1.md`


## Дополнения к требованиям витрины (Baseline 2.9)

Подтверждено заказчиком: публиковать только товары с положительным доступным остатком по выбранному предложению с учётом приоритетов поставщиков и доступности для заказа; категории для публикации выбираются администратором; «Цена по запросу» определяется только для товаров, прошедших фильтр публикации. В коде 0.7.0.3 их ещё не было; в 0.7.1-dev добавлен начальный Publisher, PostgreSQL/Docker integration ожидает проверки.

Условия Creatium, подтверждённые ответом поддержки: режим «Импорт таблицы по API»; 500 ₽/мес. за сайт за API-таблицы, без ограничения их количества; тариф сайта отдельно — 750 ₽/мес. за первый сайт и 150 ₽/мес. за последующие; `properties`, `sort`, `limit`, `skip` применяются в запросе к внешней БД. Лимиты объёма данных ещё ожидают ответа поддержки.
