# Единый реестр блокеров MVP

Стандарт MVP Delivery Gate 1.0, утверждён владельцем 11.12.2026.
База: MVP-FX-06, PR #8, ba01dd3bf030dd0051f28ceb48c2ec75905b18f9.
Реестр — оперативный индекс, не замена DEFECT_AND_RISK_REGISTER. Статусы предварительные до сверки оригинального реестра. Ответственные — инженерные роли, не отдельные люди.

| ID | Связь / требование | Критичность | Этап | Роль | Статус | Зависимость | Ближайшее действие | Доказательство закрытия |
|---|---|---|---|---|---|---|---|---|
| MVP-B01 | RUB E2E | HIGH | Прототип | Backend | VERIFIED_PROTOTYPE | Finance schema | Сохранять smoke | HTTP 200, active, 100000.00 |
| MVP-B02 | Изоляция FX | HIGH | Прототип | FX | VERIFIED_WITHOUT_FX_SCHEMA | B01 | Подтвердить изоляцию при установленной fx | USD null, RUB unchanged, причина stale |
| MVP-B03 | G1-DB-01 / точность | HIGH | MVP | Financial Manager | VERIFIED_SYNTHETIC_BATCH | Допуск реального источника | Сохранить exact raw при интеграции остальных адаптеров | Issue #17: 12/13/21/60 знаков, 61 отклонён, 100.13 из raw |
| MVP-B04 | FX-POL-R01 / допуск источников | HIGH | Production FX | FX | OPEN | Решение владельца | Проверить происхождение и независимость | Утверждение допуска и интеграционные тесты |
| MVP-B05 | FX-DB-14 / Resolved Vector | HIGH | MVP | PostgreSQL | VERIFIED_LIVE_RESOLVER_ONLY | L3 инициализация состояний | Подтвердить минимальные обязательные risk scope и начальный NORMAL | Доказанный 24-slot vector и T64 на том же контексте |
| MVP-B06 | D2–D4 | HIGH | MVP | FX | OPEN | B05 | Реализовать подготовку и ручной допуск | Recovery E2E |
| MVP-B07 | D4/E4 CAS | HIGH | MVP | Architect | OPEN | B06 | Проверить многоскоупный CAS | Конкурентные тесты |
| MVP-B08 | E3 Worker | HIGH | MVP | Backend | VERIFIED_LEASE_ONLY | B05 и writer | Подключить атомарное сохранение результата | Crash recovery |
| MVP-B09 | G1-F51-01 | HIGH | MVP | Backend | OPEN | B01 | Проверить постоянный quote override | ADMIN E2E, запрет обхода |
| MVP-B10 | SEC-01 / Publisher | HIGH | MVP | Security | BLOCKED_POSITIVE_SCOPE_PROOF | Начальный NORMAL и доказуемая независимость | Решить L3 из SCOPE_APPLICABILITY.md | T64 baseline, T65 независимый USD, T66/T67 PRODUCT |
| MVP-B11 | G1-MIG-01 / FX-DB-DRAFT-01 | HIGH | MVP | PostgreSQL | VERIFIED_DISPOSABLE_ONLY | Рабочие роли и lifecycle остаются открыты | Сохранить Gate и испытать роль реальной интеграции отдельно | Две PG16, nonowner ACL, startup reject |
| MVP-B12 | PERF-COM-01 | MEDIUM | MVP | QA | OPEN | B01 | Прогнать реальные прайсы в закрытом контуре | Import benchmark |
| MVP-B13 | UI-01 | HIGH | MVP | Frontend | OPEN | B09,B10 | Получить утверждённые эталоны | UI acceptance |
| MVP-B14 | Creatium | HIGH | Production | QA | OPEN | B10,B13 | Проверить реальный контракт | Integration evidence |
| MVP-B15 | Production readiness | HIGH | Production | DevOps | OPEN | B01–B14 | Отдельная приёмка | Решение владельца и evidence |
| MVP-B16 | E5 атомарная передача Publisher | HIGH | MVP | Architect | OPEN | B05/B10 | Проверить успешную активацию и rollback на полном proof | T64 плюс конкурентная блокировка и отсутствие устаревшей цены |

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

## MVP-PUBLISHER-01B / FX07-PUBLISHER-SYNC

База PR #11 `3ac80c55402e10f404c5529f4a46aa3b469ed373`; операции аренды перенесены из PR #10 `9f51e48209f936a2016eabc3a51f30f6b2b17944` без слияния веток. Результаты CI и окончательный SHA фиксируются в [Draft PR #12](https://github.com/assolovyev-cell/itprovision/pull/12).

| Блокер | Реализованная часть и испытание | Остаток и критерий закрытия |
|---|---|---|
| B01/B02 | Две независимые реплики прежнего HTTP smoke (T01–T16, T31), отдельная БД для кандидата fx (T17, T21, T27, T28, T32) | T18/T47 требуют доказанного допуска RUB при установленной fx |
| B03/B04/B05 | Сохранены финансовая регрессия, точность исходной ставки и тест диагностического вектора | Утверждённый допуск источника, доверенный writer и проверяемые provenance/версии вектора, T18/T25–T27 |
| B06/B07/B08 | Сохранены lease/heartbeat/retry и гибель процесса; fencing scope state дополнен epoch и policy_id (T34–T42) | Подключить реальный обработчик и отклонять его устаревшие результаты. Проверить атомарную запись при сбое, T43–T46 |
| B09/B10 | Исторические preview и глобальный стоп сохранены. При установленной fx нет числовой выдачи, включая pure RUB и отсутствие USAGE (T17, T21 частично, T28, T32) | Отдельный PRODUCT gate и постоянный override требуют рабочих контрактов, T19–T26, T29, T33 |
| B11 | Отдельные одноразовые PostgreSQL 16 для Finance Migration Gate, Worker и Publisher, миграции 001–010 и кандидат без изменений (T48/T50) | Рабочие ACL доверенного writer и read gate остаются открытыми |
| B16 | Публичный контракт и существующий fail-closed сохранены (T32/T49) | Проверяемая транзакция активации и чтение актуальных применимых scope после commit (T33/T44–T47) |

Команды на **уже подготовленной изолированной** PostgreSQL 16:

- Без fx — `python -m unittest -v tests.mvp_e2e_smoke`.
- С 001–010, закреплённым Finance и кандидатом FX 011–013 — `python -m unittest -v tests.fx_publisher_postgres` и `python -m unittest -v tests.fx_candidate_postgres` в разных БД. Для ACL-теста Publisher нужен штатный тестовый владелец схемы fx. Точные шаги подготовки закреплены в workflow, где PostgreSQL создаётся отдельно для каждого задания.

Штатный startup отказывает при обнаружении тестовых 011–013 в ledger. Проверка этого отказа сохранена отдельно. Для проверки обработчика в job Publisher TestClient отправляет ASGI HTTP-запросы без lifecycle. Прогон маршрута не подтверждает запуск Backend с кандидатом.

FX-PROOF-01: B03/B05/B07/B08/B10/B11/B16 остаются открытыми для полного FX. Проверка входов PURE_RUB и ограничения описаны в MVP_FX_PROOF_01_MATRIX.md. Доказательства и итоговый CI фиксируются в описании Draft PR.


## FX-PROOF-04 / Issue #17

Пакетный кандидат и трассировка P/W в [Draft PR #18](https://github.com/assolovyev-cell/itprovision/pull/18). Раздельные одноразовые PostgreSQL 16 для batch, writer, smoke, Finance и Supplier. T01–T75: основная матрица PR #12/#13 и её ограничения сохранены; T64–T67 остаются BLOCKED, поскольку полный scope proof и положительный baseline Publisher при fx отсутствуют. Не считать общий null подтверждением применимости PRODUCT. Файловый импорт и допуск реального API-источника остаются открытыми.

FX-PROOF-05: [Draft PR #20](https://github.com/assolovyev-cell/itprovision/pull/20). Матрица применимости и точный L3-вопрос в SCOPE_APPLICABILITY.md; статус T64–T67 — BLOCKED. Прежняя трассировка P/W/T не переименована.


## FX-PROOF-06 / Issue #21

R05–R07 реализованы отдельным кандидатом для синтетической PG16; [Draft PR #22](https://github.com/assolovyev-cell/itprovision/pull/22) содержит фактические результаты T64–T67 и IA01–IA12. Статусы production ACL, реального допуска источника, файлового импорта и восстановления D2–D4 остаются OPEN. Гранулярность блокировок и производительность не подтверждены этим тестовым кандидатом. Импорт и Pricing для этой приёмки используют предыдущие изолированные fixtures.
