# G1-MIG-01 — статический отчёт реализации-кандидата

**Исходник:** `ITProvision_0.7.1-dev_audit8-COM-integration.zip`  
**SHA-256:** `f954c4a7428b4229bde23a2aa6c81abda96120cbe39e430a0a5fd6f035564487`  
**ZIP integrity:** PASS; 181 записей.  
**Ветка:** `feature/g1-mig-01`  
**Статус:** implementation candidate; runtime acceptance pending.

## Реализовано в патче

1. Добавлена read-only функция `assert_migrations_current()`: проверяет наличие `schema_migrations`, полноту и отсутствие неизвестных версий, а также существующие проверки схемы для migration 006 и 010.
2. Убраны неявные вызовы `migrate()` из Worker (обычный режим и `--once`) и CLI `run_import.py`, `run_matching.py`, `run_pricing.py`. Вместо них выполняется read-only проверка.
3. В локальный `compose.yaml` добавлен одноразовый app-profile service `migrate`; app services ожидают его успешного завершения.
4. Добавлены четыре unit tests для gate-проверок без подключения к PostgreSQL.

## Статические проверки

- Python AST parse всех изменённых Python-файлов: PASS.
- YAML parse `compose.yaml`: PASS.
- Unified diff сопоставлен с путями исходного архива; применение к рабочей копии не выполнялось.
- Ни Worker, ни три CLI больше не содержат вызовов `migrate()`; вызов остаётся только в отдельном Compose migration service.
- Migration files 001–010 не включены в patch.

## Не выполнялось

- Unit/integration tests не запускались.
- Docker Compose не запускался.
- PostgreSQL не запускался.
- SQL не исполнялся.
- Миграции не применялись.
- Production-конфигурация и живые БД не менялись.

## Остаточные условия приёмки

- Запустить regression suite на изолированной тестовой БД.
- Проверить app profile Compose: migration service завершается до запуска API/Worker/Scheduler/CLI.
- Проверить standalone Worker/CLI при отсутствующем или неполном migration journal: ожидается fail-closed без DDL/DML.
- Отдельно проверить минимизацию прав роли мигратора. В ранее предоставленном runtime-логе роль `itprovision` имела SUPERUSER/CREATEDB/CREATEROLE; данный патч это не меняет.
- Не переносить патч в main и не применять миграции без отдельной приёмки владельца.
