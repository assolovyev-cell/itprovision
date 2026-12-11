# G1-MIG-01 — patched Backend candidate

Исходный архив: `ITProvision_0.7.1-dev_audit8-COM-integration.zip`  
Исходный SHA-256: `f954c4a7428b4229bde23a2aa6c81abda96120cbe39e430a0a5fd6f035564487`

## Применённые изменения

- Добавлена read-only проверка `assert_migrations_current()` в `db.py`.
- Worker и CLI заменяют автоматический `migrate()` на read-only gate.
- API lifespan и Scheduler проверяют готовность схемы до обслуживания запросов/запуска цикла.
- В `compose.yaml` добавлен отдельный сервис `migrate` с профилем `migration`. Он запускается явно:
  `docker compose --profile migration run --rm migrate`
- Обычный `docker compose --profile app up` не зависит от Migration Service и не запускает миграции автоматически.
- Добавлены четыре unit-теста gate; они не запускались.

## Ограничения и незакрытые части G1

- `compose.production.yaml` намеренно не изменён. В нём остаётся зависимость app-сервисов от `migrate`, поэтому production-путь пока не считается исправленным.
- Разделение PostgreSQL-ролей/DSN и устранение SUPERUSER у прикладной роли не реализованы в этом пакете.
- Не добавлена полноценная проверка владельцев схемы и ACL.
- Не проверены внешние CI workflows, deployment overrides и живые роли БД.

## Не выполнялось

SQL, миграции, Docker, PostgreSQL и тесты не запускались. Изменения не применялись к рабочей установке. Пакет является кандидатом для изолированной проверки, а не production-релизом.
