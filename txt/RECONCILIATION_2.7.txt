# Documentation Reconciliation 2.7 — отчёт сверки

**Дата:** 2026-12-06
**Исходный код:** `ITProvision_0.7.0.3_Release.zip`
**Документация:** `ITProvision_Documentation_Baseline_2.6.zip`
**Подтверждение тестов:** пользовательский Docker Desktop лог (133 unit tests + PostgreSQL integration).

## 1. Проверенные источники

- `VERSION` — 0.7.0.3.
- Git bundle — `main`, tag `v0.7.0.3`, commit `b95541fa058b6e587a63a66de34a146d03e5f7c3`; tag points to the same commit.
- Migrations — 001–009.
- `api.py` — FastAPI endpoints `/api/v1/*`; route `/creatium/connector/{dataset}` отсутствует.
- `creatium_connector.py`, migration 010, `connector_requests`, `publish_log` отсутствуют.
- Compose содержит PostgreSQL, mock OCS, app, Scheduler, Worker, API, test services.
- `tools_check_encoding.py` выполнен при сверке: `OK: кодировки соответствуют ADR-016`.
- Тестовый лог: Docker image build success; `Ran 133 tests` → `OK`; PostgreSQL integration final marker.

## 2. Найденные расхождения Baseline 2.6

| Документ / область | Было | Исправление в 2.7 |
|---|---|---|
| `ITPROVISION_MASTER.md` (root и docs/00_MASTER) | версия и состояние ссылались на 0.6.3.6; roadmap/status устарели | полностью синхронизирован с 0.7.0.3 |
| `ROADMAP.md` | актуальная точка 0.7.0, требовался прогон | актуальная точка 0.7.0.3, следующий этап 0.7.1 |
| `MODULE_READINESS.md` | часть модулей/версий отражала прежнее состояние | статусы сведены к коду и тестовому логу; отделены planned/not implemented |
| `CURRENT_STATE.md` | в Baseline 2.6 в основном верен, но неполно отражал статус модулей и отсутствие Creatium кода | уточнены доказательства, ограничения и handoff |
| `RELEASE_STATUS.md` | таблица содержала повторную строку 0.7.0 и неоднозначное резюме | нормализована последовательность релизов и подтверждение 0.7.0.3 |
| `TEST_REPORT.md` | исторические отчёты разных прогонов смешаны, некоторые ранние статусы устарели | актуальный прогон 0.7.0.3 вынесен в начало, отдельно отмечены ограничения |
| `README.md` | baseline versioning и chronology были противоречивы | введён baseline 2.7 и перечень изменений |
| Handoff | первое действие указывало начинать старый 0.6.4/0.7.0 план | следующая задача — 0.7.1 по ADR-021 |
| `DEV_PLAN_0.7.0.md` | статус ожидал подтверждения | статус обновлён на подтверждённый 0.7.0.3 |
| `DEV_PLAN_0.7.1.md` | цель упоминала приём заказов, но scope исключал его | граница релиза уточнена: заказной webhook не входит в 0.7.1 |
| `PROJECT_REQUIREMENTS.md` | FR-10 предполагал push-модель, не соответствующую ADR-021 | FR-10 приведён к pull/read-only модели; старое покрытие 0.6.3.3 помечено историческим |
| `ARCHITECTURE.md` | исследование методов Creatium оставалось открытым вопросом | исследование отмечено завершённым; кабинетные проверки оставлены как блокирующие перед внедрением |

## 3. Подтверждённое состояние

- Последний релиз: 0.7.0.3; подтверждён пользователем.
- Unit tests: 133/133.
- PostgreSQL integration: пройден; миграции, drift repair, Scheduler, Worker, OCS, Demo, matching, pricing, API, file price import.
- File profiles: 3Logic 8224, SoftTroni 2216, H3C 109, servers_stock 18.
- SoftTroni: 2216 products, 57 skipped, 962 currency conversions, prices in RUB.
- Production, Creatium connector, Admin UI, incremental flows не реализованы.

## 4. Важное различие ADR и реализации

ADR-021 принят и задаёт pull/read-only модель: Creatium опрашивает API ITProvision. Но в релизном коде нет connector module, route, migration 010 или request log. Поэтому 0.7.1 остаётся следующим релизом, а не выполненной функцией.

## 5. Изменения пакета 2.7

Обновлены: `README.md`, `ITPROVISION_MASTER.md`, `docs/00_MASTER/ITPROVISION_MASTER.md`, `ROADMAP.md`, `MODULE_READINESS.md`, `RELEASE_STATUS.md`, `TEST_REPORT.md`, `CHANGELOG.md`, `CURRENT_STATE.md`, `NEXT_CHAT_INSTRUCTIONS.md`, `PROJECT_REQUIREMENTS.md`, `ARCHITECTURE.md`, `DEV_PLAN_0.7.0.md`, `DEV_PLAN_0.7.1.md`, `CREATIUM.md`; добавлен этот отчёт. Текстовые зеркала `txt/` синхронизированы для актуальных status/handoff/plan документов.

## 6. Не менялось

- Исходный продуктовый код.
- SQL migrations.
- API contracts и архитектурные ADR.
- Структура и реализация приложения.

## 7. Приёмка

Documentation Reconciliation 2.7 готов к использованию как актуальный документационный baseline. Следующий этап разработки — 0.7.1; перед кодом требуется проверить тарифные и polling ограничения в кабинете Creatium.
