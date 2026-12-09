# G1-MIG-01 — централизованный Migration Gate

Исходный Backend snapshot: `ITProvision_0.7.1-dev_audit8-COM-integration.zip`
SHA-256: `f954c4a7428b4229bde23a2aa6c81abda96120cbe39e430a0a5fd6f035564487`

## Применение кандидата

Извлеките ZIP Backend, перейдите в каталог `ITProvision_0.7.1-dev` и примените:

```powershell
git apply <путь-к-G1-MIG-01.patch>
```

Патч изменяет только `db.py`, `worker.py`, три CLI-файла, `compose.yaml` и добавляет `tests/test_migration_gate.py`.

## Что меняется

- Единственный штатный путь применения схемы в app-профиле Compose — отдельный сервис `migrate`.
- Worker и CLI не применяют миграции автоматически; они проверяют полноту схемы read-only.
- App-сервисы ждут `service_completed_successfully` от migration service.
- Изолированный PostgreSQL integration test harness сохраняет свой собственный migrate flow для тестовой БД.
- Production Compose уже имел отдельный migration service; его конфигурация не меняется.

## Ограничения

Миграции 001–010 не редактируются. SQL не исполнялся. Тесты, Docker Compose и PostgreSQL не запускались. Патч не применён к рабочей среде автоматически.
