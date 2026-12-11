# G1-CLOUD-BASE-01 — сверка Backend baseline

**READY_FOR_SYSTEM_ARCHITECT_REVIEW.** Documentation Interim 2.15.30. Готовность ITProvision 65%. Production NOT CONFIRMED.

Актуальная база для будущей утверждённой рабочей ветки — **Backend 0.7.1-dev ACL FIX 2** из `ITProvision_ACL_FIX_2_PG16_KIT_FIX_03_REVIEW_BUNDLE.zip`. Проверен загруженный с Drive архив. SHA-256 `473535885ecc80c4f92585b3f1912314b41ff3582ce06f54005776825ddb182e`, ZIP CRC PASS, внешний манифест **237/237** с полной сверкой состава, манифест Backend **193/193** и манифест миграций **10/10**. Пересчитаны и подтверждены хеши дерева Backend, реализации Gate и манифеста миграций. [Архив ACL FIX 2](https://drive.google.com/file/d/1pDMt8ZfiJoZuNFsv6oO3VNBqLdy_m4A1/view)

| Источник | Снимок | Содержимое |
|---|---|---|
| `itprovision/main` | `4b57c043d6f15109c14e6dc3a3a791c3ce824317` | Один audit8 ZIP, 181 файл внутри. |
| `itprovision/feature/g1-mig-01` | `e93b16a85eecc6c02766c000ab81624b2faa2739` | Побайтно тот же audit8 ZIP, три документа и патч. |
| `ITProvision-Codex-Context/skill/itprovision-engineering-1.1-review` | `c96744bacfad10acdde94701f72504c5b715941d` | AGENTS.md, Engineering Skill, references и checkpoint. Применён регламент Task Exchange 1.1 / Governance 2.0. |

[main](https://github.com/assolovyev-cell/itprovision/tree/4b57c043d6f15109c14e6dc3a3a791c3ce824317) · [feature](https://github.com/assolovyev-cell/itprovision/tree/e93b16a85eecc6c02766c000ab81624b2faa2739) · [контекст](https://github.com/assolovyev-cell/ITProvision-Codex-Context/tree/c96744bacfad10acdde94701f72504c5b715941d) · [регламент](https://drive.google.com/drive/folders/10rztUG1yyR5gTpR7U48aFP9lRCJ3N6Nw)

## Что уже присутствует в ACL FIX 2

- `db.py` проверяет набор и SHA-256 миграций, содержит read-only проверку журнала и схемы `assert_migrations_current()`, транзакционную advisory-блокировку и защищённый интеграционный путь `migrate()`. Статически прямые вызовы `migrate()` найдены в `tests/postgres_integration.py` трижды. Worker, Scheduler, API readiness и три CLI импорта, сопоставления и ценообразования используют проверку готовности.
- `migration_service.py` связывает запись разрешения с БД, кластером, ролью, релизом и хешами manifest/implementation. Сверяет PRE, POST и ledger, останавливается на дрейфе. Каталог проверяется отдельно от ACL. Тестовый `--inspect-test-catalog` использует интеграционный read-only путь.
- `config_guard.py`, `compose.yaml`, `compose.production.yaml` и `compose.secrets.yaml` разделяют DSN и области приложения, мигратора и тестового runner. Выделенный `migrate` использует профиль `migration` и `python -m migration_service`; обычные сервисы не получают его DSN.
- `migration_security.py` проверяет роли, членства, ownership и ACL, в том числе PUBLIC, default privileges, schema, database, routines и sequences. Оба bootstrap-скрипта содержат защитные проверки и P19 PRE/POST для ACL функции `pg_control_system()`. В архиве присутствуют контрактные и интеграционные тесты.

## Конфликты feature с актуальной базой

Патч проверен текстовым сопоставлением блоков с исходниками. Его 11 исходных блоков совпадают с audit8, двенадцатый добавляет файл. В ACL FIX 2 шесть итоговых блоков Worker и CLI уже присутствуют в точном виде. В `db.py` и существующем `tests/test_migration_gate.py` контракт изменён. В `compose.yaml` четыре старых контекста ещё совпадают, однако их добавления возвращают зависимость прикладных сервисов от мигратора.

Содержимое feature-патча задаёт `migrate` в профиле `app`, использует общий `DATABASE_URL` и прямой вызов `db.migrate()`. Это конфликтует с отдельным профилем, отдельными DSN-файлами и выделенным entrypoint ACL FIX 2. Документ feature упоминает `run_migrations.py` и отдельный candidate ZIP. Ни этого ZIP, ни файла entrypoint в дереве feature нет. Сравнение охватывает фактическое дерево ветки и её патч, а также байты принятого ACL FIX 2. Патч не применялся.

## Точный состав будущей рабочей ветки

Инвентарь `FILE_DIFF_INVENTORY.json` содержит все **193** относительных пути Backend, ZIP member, размер, SHA-256 и сравнение с audit8. Разница — **162** идентичных, **19** изменённых, **12** добавленных, **0** удалённых. Для будущей операции источником списка является только префикс `Backend/ACL_FIX_2/ITProvision_0.7.1-dev/`. Runtime Kit, внешние документы и тестовые артефакты самого review bundle находятся вне этого префикса. Файлы G1-MIG-01 внутри Backend входят в инвентарь. Внешние рабочие секреты, StateRoot и исторические evidence не переносились.

Миграции **001–010 побайтно совпали** между ACL FIX 2 и audit8 ZIP из обеих веток, SHA-256 каждой приведён в инвентаре. Папка активных миграций содержит ровно эти 10 файлов. 011–014 отсутствуют.

Docker, SQL, PostgreSQL, тесты, миграции и Runtime B имеют статус **NOT RUN**. Backend, ветки и защищённые артефакты не изменялись. Рабочая ветка пока не создавалась. Отчёт фиксирует статическую базу и пересечения; runtime и правила последующего принятия ветки остаются за отдельной процедурой.
