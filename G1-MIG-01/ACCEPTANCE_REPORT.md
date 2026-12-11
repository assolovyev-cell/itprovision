# G1-MIG-01 — отчёт о подготовке patched Backend

**Исходный SHA-256:** `f954c4a7428b4229bde23a2aa6c81abda96120cbe39e430a0a5fd6f035564487`  
**ZIP integrity исходника:** PASS  
**Статус:** PATCHED CANDIDATE / RUNTIME NOT RUN

## Изменённые файлы

- `db.py`
- `worker.py`
- `run_import.py`
- `run_matching.py`
- `run_pricing.py`
- `api.py`
- `scheduler_service.py`
- `compose.yaml`
- `tests/test_migration_gate.py` (новый)

Добавлены `G1-MIG-01/README.md` и этот отчёт.

## Поведение

Приложение выполняет read-only сверку журнала миграций и критических объектов. При отсутствии журнала, отсутствующих/неизвестных версиях или обнаруженном drift запуск блокируется диагностической ошибкой. Автоматического DDL/DML из этих gate-проверок нет.

В локальном Compose Migration Service доступен через отдельный профиль `migration` и запускается явно. Обычный app profile не имеет зависимости от него.

## Неизменённые материалы

- `migrations/001–010` — без изменений.
- `compose.production.yaml` — без изменений.
- Все остальные исходные файлы сохранены.

## Статические проверки

- Python AST parse изменённых Python-файлов: будет выполнен при упаковке.
- YAML parse `compose.yaml`: будет выполнен при упаковке, если YAML parser доступен.
- Тесты, Docker, PostgreSQL и SQL не запускались.

## Остаточные блокеры

1. Production Compose всё ещё автоматически зависит от migration service.
2. Runtime и migration PostgreSQL roles/DSN ещё не разделены.
3. Фактические PostgreSQL ACL, owners и login privileges не проверялись.
4. Изолированная runtime-приёмка не проводилась.

Не переносить в `main` и не применять к production до отдельной приёмки.
