# G1-F51-01 — программа испытаний PostgreSQL 16 / 1.0
Статус: PREPARED / NOT RUN. Исполнение BLOCKED до отдельного разрешения владельца. Текст программы не является разрешением и не содержит запускающего entrypoint.
База Storage Design 1.0: 28bcf1ce22b9c46e6f44691ea1440eec8e8a5e42. Артефакт STORAGE_CANDIDATE.DRAFT.sql, точный SHA-256 в CANDIDATE_SHA256SUMS.txt. Исходные Q01–Q12 не переименованы. Ввести отдельные ST01–ST12 для структуры, не выдавать их за рабочую F5.1.

## 1. Предварительные ворота (до любого SQL)
- Владелец отдельно утверждает точный commit, SHA-256 кандидата, согласованный PRE/POST fingerprint, scope испытаний, disposable endpoint/cluster identity, разрешённые роли и действия, в том числе bootstrap, fixtures, rollback, restore, disposal. Без этого STOP.
- Использовать только новый или отдельно согласованный изолированный PG16, не существующий production/development DB. admin database postgres, child database itprovision_test, одинаковый заранее подтверждённый endpoint и разные DB names. Явная передача child DSN, opt-in, server major=16 и system identifier проверяются только в будущем разрешённом запуске. Полные DSN и секреты не логировать.
- Сверить exact approved manifest 001–010 и pinned candidates с утверждённым reference; отсутствие исходного manifest означает BLOCKED, не подменять его хэшами текущей ветки. Подготовить разрешённый PRE schema snapshot. Для минимальной структурной фикстуры допустима отдельно согласованная таблица master_products с BIGINT PK (не доказательство совместимости реального Backend); для upgrade lane требуется точная разрешённая копия целевой схемы.
- Read-only inventory: владельцы БД/схемы/таблиц, role attributes, membership/SET ROLE, effective/default grants, существующие таблицы/sequence/function/trigger names, parent FK. Нет подтверждённых ролей и ожидаемого PRE — STOP. Все новые объекты должны отсутствовать; смешанное состояние/коллизия/drift — STOP без repair. Перед установкой сравнить целевой fingerprint с отдельным одобренным контрактом. После установки сверить POST (раздел 2). Не добавлять запись о кандидате в ledger 001–010.
- Будущий исполнитель обязан прекратить исполнение на первой SQL-ошибке, откатить незавершённую транзакцию и зафиксировать exit code. Не запускать общий migrate(), Docker Compose, существующий CI, произвольные тестовые hooks. Эти действия не входят автоматически в разрешение на ST.

## 2. Ожидаемый POST fingerprint (проектный перечень)
Схема public: master_product_quote_mode_events и master_product_quote_modes; точный состав/тип/NOT NULL полей из DRAFT; identity sequence master_product_quote_mode_events_id_seq; PK, три UK history, FK к master_products(id) RESTRICT для обеих таблиц, current-event composite FK; checks revision, enum, change, actor/reason; две BEFORE triggers: row UPDATE/DELETE и statement TRUNCATE; function RETURNS trigger, SECURITY INVOKER, фиксированный search_path. Нет backfill, новых объектов в fx, изменения старых объектов или ledger. PUBLIC не получает прав на новые таблицы, sequence и функцию. Фактические владельцы, наследуемые права, catalog visibility, точные index/constraint definitions сверить с одобренной средой. Это проект fingerprint, не готовый проверенный verifier.

## 3. ST01–ST12 — структурная приёмка
Все NOT RUN. Положительные изменения ниже — только синтетические данные в будущей разрешённой disposable среде. Fixtures создаёт явно разрешённый тестовый principal; не выдавать тестовые вставки за операцию ADMIN.

| ID | Действие (будущее) | Ожидаемый результат |
|---|---|---|
| ST01 | Предварительная сверка target/manifest/owner/PRE; неверный hash, endpoint, mixed schema | STOP до записи |
| ST02 | Установить точный кандидат на пустые новые объекты в чистой разрешённой PG16 fixture и отдельно на разрешённой копии базовой схемы | POST fingerprint совпадает; обе таблицы пусты; старые объекты/ledger неизменны |
| ST03 | Повтор установки; отдельно controlled drift | Gate отказывает; если проверяется прямой повтор в отдельной разрешённой fixture — первая коллизия откатывает транзакцию, без repair |
| ST04 | Допустимая пара event AUTO→REQUEST rev1 и current в одной транзакции; второй event REQUEST→AUTO rev2 | Две версии истории, current rev2, FK действителен, старые записи цены не менялись (при их наличии) |
| ST05 | Неверный режим, null, revision<=0, пустой actor/reason, old=new | Отказ ограничений; rollback; точный SQLSTATE/constraint в evidence |
| ST06 | Несуществующий master; отсутствующий event; event другого master/revision/mode | FK отказ; нет несогласованного current |
| ST07 | Повтор master_id/revision/operation_id; duplicate current | UK/PK отказ; не путать с будущей бизнес-идемпотентностью |
| ST08 | UPDATE/DELETE/TRUNCATE истории, удаление master с историей | Отказ триггера или FK; история сохранена. Отдельно отметить привилегированные обходы и фактическую роль |
| ST09 | Отказ после event до current; имитация ошибки в install до COMMIT отдельной разрешённой fixture | Полный rollback обеих записей/объектов; сравнение PRE fingerprint |
| ST10 | Новый обычный тестовый principal, PUBLIC/effective permissions; инвентаризация owner/default grants | Нет неразрешённых прав на новые объекты; если grants из окружения дают доступ — FAIL/BLOCKED, не исправлять автоматически |
| ST11 | Две конкурентные fixture-транзакции на тот же revision/operation_id | Ограничения не допускают два одинаковых ключа; одна согласованная пара, другая отклонена/откачена. Не доказательство рабочего CAS |
| ST12 | Restart/backup/restore отдельной разрешённой среды, current+history; сверка хэшей 001–014/pinned, ledger и old objects | Данные и связи сохраняются, ни одна старая миграция не изменена; без удаления истории для rollback |

## 4. Отдельный этап рабочей интеграции Q01–Q12
ST не закрывает Q. Q01–Q06 требуют общего authoritative eligibility и Publisher projection; Q07 — аутентифицированного ADMIN, защищённого writer и действительных runtime principals; Q08 — атомарности, monotonic CAS, replay и eligibility race, а не только UK; Q09 — действующего readiness/ошибок чтения и restart; Q10 — публичного контракта, SEC-01, snapshot/cache; Q11 — согласованной полной регрессии, Q12 — трассировки G28-T11–T13. В данном кандидате отсутствуют write API, grants и функции записи, проверка actor/role, lock order, read projection. Ни один Q-тест не разрешён или не выполнен. Issue #23 и B09 остаются OPEN.

## 5. Evidence и восстановление
Будущий отчёт: owner authorization, безопасный environment record (server version, cluster ID, database, principal без секретов), exact commit/manifest, PRE/POST catalog fingerprint, фактические команды/exit codes, expected/actual SQLSTATE, число строк до/после, результаты обеих lanes, rollback/restore и ST/Q status отдельно. Любой неподтверждённый сценарий NOT RUN или BLOCKED, не PASS. При failure не повторять автоматически, не применять repair. Изменение production/рабочей БД, удаление данных, DROP с активными REQUEST не разрешены; восстановление только по отдельной процедуре. Независимый review и разрешение Backend integration после структурного gate.
