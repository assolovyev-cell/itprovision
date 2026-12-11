# Статус релизов

**Версия документа:** 2.7 · **Дата:** 2026-12-06

| Версия | Основной результат | Состояние | Подтверждение |
|---|---|---|---|
| 0.3.0 | PostgreSQL foundation, migrations, transactional import | `[ПРОВЕРЕНО]` | migration 001, release report |
| 0.4.0 | Matching and master_products | `[ПРОВЕРЕНО]` | migration 002, matching tests |
| 0.5.0 | Supplier offer selection and hierarchical pricing | `[ПРОВЕРЕНО]` | migration 003, pricing tests |
| 0.6.1 | Supplier registry | `[ПРОВЕРЕНО]` | migration 004, registry tests |
| 0.6.2 | Scheduler and PostgreSQL queue | `[ПРОВЕРЕНО]` | migration 005, Scheduler integration |
| 0.6.3 | Sync Worker | `[ПРОВЕРЕНО]` | migration 006, Worker tests |
| 0.6.3.1 | `next_after()` fix | `[ПРОВЕРЕНО]` | unit tests and release report |
| 0.6.3.2 | Schema recovery | `[ПРОВЕРЕНО]` | user-confirmed unit tests; later integration confirmation |
| 0.6.3.3 | Migration serialization and isolated test DB | `[ПРОВЕРЕНО]` | later full integration run; D-02 was test scenario defect |
| 0.6.3.4 | Mock scenario reset fix (D-02) | `[ПРОВЕРЕНО]` | subsequent 0.6.3.5+ integration runs |
| 0.6.3.5 | UTF-8 standard (ADR-016) | `[ПРОВЕРЕНО]` | encoding checker and full integration |
| 0.6.3.6 | Risk controls and Git repository (ADR-017) | `[ПРОВЕРЕНО]` | user-confirmed integration run |
| 0.6.3.7 | Secret reference contract (ADR-018) | `[ПРОВЕРЕНО]` | migration 007 and integration |
| 0.6.3.8 | Unit test auto-discovery | `[ПРОВЕРЕНО]` | 64/64 unit tests and integration |
| 0.6.4 | HTTP API (ADR-019) | `[ПРОВЕРЕНО В 0.6.4.1]` | HTTP checks included in 0.7.0.3 run |
| 0.6.4.1 | D-03 JSONB config fix | `[ПРОВЕРЕНО]` | HTTP API integration checks passed |
| 0.7.0 | Normalizer and file suppliers (ADR-020) | `[ПРОВЕРЕНО]` | file parsing/import verified in 0.7.0.3 |
| 0.7.0.1 | D-04 connection PATCH; D-05 adapter_code | `[ПРОВЕРЕНО]` | HTTP and file supplier checks |
| 0.7.0.2 | D-06 integration cleanup | `[ПРОВЕРЕНО]` | full 0.7.0.3 run |
| 0.7.0.3 | D-07 conversion counter | `[ПРОВЕРЕНО]` | 133 tests + PostgreSQL integration; 962 conversions logged |
| 0.7.1-dev | Creatium connector, Publisher, master categories, migration 010 | `[РЕАЛИЗОВАНО, НЕ ПРОВЕРЕНО]` | 14/14 connector unit tests + py_compile OK; PostgreSQL/Docker and Creatium cabinet checks pending |
| 0.7.2 | Expand catalog/price/stock data and publication workflow | `[ЗАПЛАНИРОВАНО]` | roadmap |
| 0.8.0 | Full automatic cycle | `[ЗАПЛАНИРОВАНО]` | roadmap |
| 0.8.5 | Russian admin panel | `[ЗАПЛАНИРОВАНО]` | roadmap |
| 0.9.0 | Additional suppliers | `[ЗАПЛАНИРОВАНО]` | roadmap |
| 0.9.5 | Load/security/backup and recovery | `[ЗАПЛАНИРОВАНО]` | roadmap |
| 1.0.0 | Production on Timeweb VPS | `[ЗАПЛАНИРОВАНО]` | roadmap |

## Текущий статус

- Последняя версия кода: **0.7.0.3**.
- Последний подтверждённый релиз: **0.7.0.3**.
- Commit/tag: `b95541fa058b6e587a63a66de34a146d03e5f7c3` / `v0.7.0.3`.
- 133/133 unit tests — OK; PostgreSQL integration — финальный маркер получен.
- Все дефекты D-01…D-07 закрыты в подтверждённой линии релизов.
- Production не развёрнут; Creatium connector и Admin UI не реализованы.
- Текущая рабочая ветка — 0.7.1-dev; последний подтверждённый релиз — 0.7.0.3.

## Правило статуса

`[ПРОВЕРЕНО]` означает, что есть подтверждение тестом/логом на указанной версии. Код без прогона — `[РЕАЛИЗОВАНО, НЕ ПРОВЕРЕНО]`. Дизайн/ADR без кода — `[ЗАПЛАНИРОВАНО]`. Тестовый прогон не подтверждает production deployment или реальную интеграцию с кабинетом Creatium.


## 0.7.1-dev — промежуточный статус

Кодовый слой реализован. Не объявлять релиз завершённым до Docker unit suite, PostgreSQL integration, migration drift test и проверки реального Creatium API-table import.
