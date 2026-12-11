# Единый реестр блокеров MVP

Стандарт MVP Delivery Gate 1.0, утверждён владельцем 11.12.2026.
База: MVP-FX-06, PR #8, ba01dd3bf030dd0051f28ceb48c2ec75905b18f9.
Реестр — оперативный индекс, не замена DEFECT_AND_RISK_REGISTER. Статусы предварительные до сверки оригинального реестра. Ответственные — инженерные роли, не отдельные люди.

| ID | Связь / требование | Критичность | Этап | Роль | Статус | Зависимость | Ближайшее действие | Доказательство закрытия |
|---|---|---|---|---|---|---|---|---|
| MVP-B01 | RUB E2E | HIGH | Прототип | Backend | VERIFIED_CI | Finance schema | Сохранить регрессию | PG16: две реплики smoke, run 48831764826 |
| MVP-B02 | Изоляция FX | HIGH | Прототип | FX | VERIFIED_CI | B01 | Сохранить регрессию | PG16: USD null, RUB unchanged, причина stale |
| MVP-B03 | G1-DB-01 / точность | HIGH | MVP | Financial Manager | OPEN | FX schema | Проверить исходную точность | Эталонные Decimal и DB тесты |
| MVP-B04 | FX-POL-R01 / допуск источников | HIGH | Production FX | FX | OPEN | Решение владельца | Проверить происхождение и независимость | Утверждение допуска и интеграционные тесты |
| MVP-B05 | FX-DB-14 / Resolved Vector | HIGH | MVP | PostgreSQL | OPEN | B03 | Связать вектор с расчётом | DB и Pricing tests |
| MVP-B06 | D2–D4 | HIGH | MVP | FX | OPEN | B05 | Реализовать подготовку и ручной допуск | Recovery E2E |
| MVP-B07 | D4/E4 CAS | HIGH | MVP | Architect | OPEN | B06 | Проверить многоскоупный CAS | Конкурентные тесты |
| MVP-B08 | E3 Worker | HIGH | MVP | Backend | IN_PROGRESS | B05 | Подключить аренду к обработчику пересчёта | PG16: lease, heartbeat, retry, fencing и гибель процесса проверены. Пересчёт и публикация ожидают проверки |
| MVP-B09 | G1-F51-01 | HIGH | MVP | Backend | OPEN | B01 | Проверить постоянный quote override | ADMIN E2E, запрет обхода |
| MVP-B10 | SEC-01 / Publisher | HIGH | MVP | Security | OPEN | B01,B02 | Проверить публичные datasets и альтернативу | Contract tests |
| MVP-B11 | G1-MIG-01 / FX-DB-DRAFT-01 | HIGH | MVP | PostgreSQL | OPEN | B03 | Сверить ACL и migration evidence | PG16 regression, negative ACL |
| MVP-B12 | PERF-COM-01 | MEDIUM | MVP | QA | OPEN | B01 | Прогнать реальные прайсы в закрытом контуре | Import benchmark |
| MVP-B13 | UI-01 | HIGH | MVP | Frontend | OPEN | B09,B10 | Получить утверждённые эталоны | UI acceptance |
| MVP-B14 | Creatium | HIGH | Production | QA | OPEN | B10,B13 | Проверить реальный контракт | Integration evidence |
| MVP-B15 | Production readiness | HIGH | Production | DevOps | OPEN | B01–B14 | Отдельная приёмка | Решение владельца и evidence |
| MVP-B16 | E5 атомарная передача Publisher | HIGH | MVP | Architect | OPEN | B07,B10 | Проверить атомарную активацию и чтение | Transaction / Publisher E2E |

B01–B02: кандидат tests/mvp_e2e_smoke.py, commit 7a324dacc70c7d35d6bc2526f60811dd3d59818b; CI commit ce9481dad030fa94819b342125a09670879a16be. Результат нового теста NOT RUN на момент создания реестра. Исторический CI #48824152453 не доказывает прохождение нового теста.

Команда на подготовленной disposable PG16: `python -m unittest -v tests.mvp_e2e_smoke`.
Не запускать на рабочей БД. Не применять 014; 001–010 неизменны.

Временный режим CI: полный существующий PG16 workflow на каждый PR, включая smoke. Разделение FAST/FULL и защита обязательных checks требуют завершения. Не объявлять AC06/AC07 закрытыми только по наличию YAML.

## MVP-FX-07 — результаты промежуточного CI

На [коммите 0d802e1](https://github.com/assolovyev-cell/itprovision/commit/0d802e196b80ba11ec602d45d3e3f1e3dbea2d53) прошли четыре задания [PostgreSQL 16 CI](https://github.com/assolovyev-cell/itprovision/actions/runs/48831764826).
Тест B08 завершает дочерний процесс после фиксации аренды. Для детерминированности тест переводит срок аренды в истёкший в тестовой БД, после чего проверяет выдачу нового токена, отказ старого токена, отложенный retry, устаревшую генерацию и исчерпание попыток. Политика задержки 10/20 секунд реализована для кандидата и не является новым утверждённым правилом TEAM.

B04–B07, B11 и B16 остаются открытыми. Для допуска источников, рыночного резервирования, порогов восстановления и постоянного backfill применяются решения владельца. Тест гибели процесса подтверждает аренду задачи в PostgreSQL. Проверка полного FX-обработчика, D2–D4 и публикации остаётся открытой.
