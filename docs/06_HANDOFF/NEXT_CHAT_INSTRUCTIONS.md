# Инструкция для следующего рабочего сеанса

> 2026-12-08: кандидат audit4-sec01, версия 0.7.1-dev. SEC-01 реализован в отдельной копии audit3; локальный retest PASS для доступных тестов; полный Docker/PostgreSQL NOT RUN. Реальные H3C/servers_stock разобраны. См. SEC01_CANDIDATE_NOTES.md. Ниже сохранена историческая информация. Production не утверждён.


**Версия документа:** 2.8 · **Дата:** 2026-12-06

## Старт

1. Прочитать `ITPROVISION_MASTER.md` и `docs/06_HANDOFF/CURRENT_STATE.md`.
2. Проверить `VERSION` (0.7.1-dev), Git branch `feature/creatium-publisher-0.7.1` и base commit `b95541fa058b6e587a63a66de34a146d03e5f7c3`.
3. Прочитать `docs/00_MASTER/DEV_PLAN_0.7.1.md`, `docs/03_MODULES/PUBLISHER.md`, `docs/04_INTEGRATIONS/CREATIUM.md`, `docs/02_DATABASE/MIGRATIONS_HISTORY.md`, ADR-021.
4. 0.7.1-dev уже содержит migration 010, `creatium_connector.py`, Publisher API и 14 unit-тестов. Не переписывать их до анализа тестовых ошибок.
5. Сначала выполнить Docker unit/PostgreSQL integration прогон на машине пользователя:
   `docker compose --profile test build --no-cache itprovision-tests`
   `docker compose --profile test run --rm itprovision-tests`
6. Исправлять найденные дефекты, сохраняя архитектуру. Затем проверить реальный Creatium API-table import в кабинете.

## Инварианты

- Не менять утверждённую архитектуру без ADR и согласования.
- PostgreSQL остаётся БД и очередью; не вводить Redis/Celery.
- Scheduler и Worker раздельны.
- Новый поставщик — через `SupplierAdapter`.
- Не терять прежние валидные данные при ошибочной/неполной загрузке.
- Витрина использует единый `master_categories`, а не `supplier_categories`.
- Публиковать только при доступном для заказа выбранном предложении, свежем положительном доступном остатке и разрешённой категории.
- Статус `request` вычислять только после прохождения фильтра публикации.
- Не считать тестовый Docker-прогон production deployment.
- `.txt` зеркала синхронизировать с `.md`.

## Завершение релиза

После успешных проверок обновить код, миграции, тесты, README, CHANGELOG, RELEASE_STATUS, TEST_REPORT, DATABASE_SCHEMA, CURRENT_STATE, ROADMAP, MODULE_READINESS, ADR при необходимости и инструкции передачи. Добавить релизный отчёт, tag и bundle. Не перезаписывать предыдущие релизы. До прохождения полного Docker/PostgreSQL и Creatium cabinet tests не объявлять 0.7.1 завершённым.

## Открытые вопросы

- Максимальный размер/число строк ответа Creatium, частота запросов, тайм-ауты и polling interval.
- Поддерживает ли форма API-импорта динамическую HMAC-подпись тела; если нет — использовать token-only через HTTPS после согласования.
- Изображения сейчас берутся по исходным прямым URL; собственное storage/proxy/versioning не реализовано.
