# Единый реестр блокеров MVP

Стандарт MVP Delivery Gate 1.0, утверждён владельцем 11.12.2026.
База: MVP-FX-06, PR #8, ba01dd3bf030dd0051f28ceb48c2ec75905b18f9.
Реестр — оперативный индекс, не замена DEFECT_AND_RISK_REGISTER. Статусы предварительные до сверки оригинального реестра. Ответственные — инженерные роли, не отдельные люди.

| ID | Связь / требование | Критичность | Этап | Роль | Статус | Зависимость | Ближайшее действие | Доказательство закрытия |
|---|---|---|---|---|---|---|---|---|
| MVP-B01 | RUB E2E | HIGH | Прототип | Backend | IN_PROGRESS | Finance schema | Запустить smoke | HTTP 200, active, 100000.00 |
| MVP-B02 | Изоляция FX | HIGH | Прототип | FX | IN_PROGRESS | B01 | Запустить stale FX smoke | USD null, RUB unchanged, причина stale |
| MVP-B03 | G1-DB-01 / точность | HIGH | MVP | Financial Manager | OPEN | FX schema | Проверить исходную точность | Эталонные Decimal и DB тесты |
| MVP-B04 | FX-POL-R01 / допуск источников | HIGH | Production FX | FX | OPEN | Решение владельца | Проверить происхождение и независимость | Утверждение допуска и интеграционные тесты |
| MVP-B05 | FX-DB-14 / Resolved Vector | HIGH | MVP | PostgreSQL | OPEN | B03 | Связать вектор с расчётом | DB и Pricing tests |
| MVP-B06 | D2–D4 | HIGH | MVP | FX | OPEN | B05 | Реализовать подготовку и ручной допуск | Recovery E2E |
| MVP-B07 | D4/E4 CAS | HIGH | MVP | Architect | OPEN | B06 | Проверить многоскоупный CAS | Конкурентные тесты |
| MVP-B08 | E3 Worker | HIGH | MVP | Backend | OPEN | B05 | Проверить lease/fencing | Crash recovery |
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

## MVP-PUBLISHER-01A

Контрольная точка PR #9 `a083df9f31504ac52a7c6069772510565ede77dc` — [CI 4/4 PASS](https://github.com/assolovyev-cell/itprovision/actions/runs/48926367460).

| Связь | Подтверждено | Остаётся открытым |
|---|---|---|
| MVP-B01/B02 | Два разных мастер-товара. Рублёвый товар публикуется независимо от устаревшего курса другого товара | Полный валютный контур |
| MVP-B10, TEAM-R03 | Один мастер-товар, разные поставщики. Независимый OCS RUB проходит финансовую проверку и сверку snapshot. USD остаётся заблокирован. Публичный контракт проверен по фиксированному набору полей | Интеграция применимых блокировок схемы fx, срок стабильного переключения, реальный Creatium |
| MVP-B03/B05–B09/B16 | Действующие финансовые ограничения, stale snapshot, ручной финансовый предпросмотр и глобальный стоп Publisher проверены | Постоянная ручная цена/quote override, блокировка отдельного товара, FX writer, D2–D4, CAS и атомарная активация |
| MVP Delivery Gate | FAST запускает unit-тесты. FULL требует success от FAST, интеграции, матрицы из двух smoke и Migration Gate. Пропущенный, упавший или отменённый обязательный job вызывает отказ FULL | Защита ветки на GitHub требует отдельной сверки. API чтения настроек вернул HTTP 403 |

Смешанная публикация сохраняет null при обнаружении схемы fx до подключения её блокировок к Publisher. Сценарий T15 подтверждает существующий глобальный выключатель. Приёмка блокировки отдельного товара остаётся BLOCKED. T12 подтверждает существующий предпросмотр и сохранение действующей публичной цены. Постоянная ручная операция остаётся BLOCKED.

Ожидания T01–T16 закреплены в MVP_PUBLISHER_01A_TEST_MATRIX.md. Доказательства двух независимых PostgreSQL HTTP запусков на коммите `06a272bedf2fc4a832689a71508c3c99fd4af7ef` — [GitHub Actions](https://github.com/assolovyev-cell/itprovision/actions/runs/48927154512).
