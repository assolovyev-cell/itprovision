# MVP-ADAPTER-01 — единая выборка категорий

Issue #37. База PR #36 4af63d8095cc62c23bbebef09b490a5767343e0f. ChatGPT по прямому поручению владельца вместо Codex. L2, независимая архитектурная приёмка отдельно. Не CLAIM Task Exchange.

Сверены supplier_contract.py, adapters/file_price.py, adapters/mapped_price.py, importer.py, docs/03_MODULES/SUPPLIER_ADAPTERS.md, docs/03_MODULES/IMPORT_ENGINE.md, tests/test_supplier_mvp.py и tests/import_postgres_integration.py. Старые описания Import Engine не отражают наличие нового декларативного адаптера.

## Изменение

FilePriceAdapter ранее учитывал запрос категорий и предков, MappedPriceAdapter возвращал всё. Общий helper selected_file_categories следует parent_external_id и сохраняет действующую семантику файлового адаптера: пустой запрос — весь файл, непустой — указанные категории и их предки. Потомки не добавляются автоматически. Порядок предложений сохраняется. MappedPriceAdapter сначала валидирует весь файл, затем выполняет выборку. Если snapshot=True и выборка исключает хотя бы одно предложение, возвращается явная ошибка; неполный результат не выдаётся как полный снимок. Флаг full_snapshot не меняется. Importer запрашивает все конечные категории; этот сценарий проверен unit с товарами на родительских уровнях. Изменение не устанавливает правила выбора категорий публичного каталога. OCS, Demo, source_evidence, get_content, финансовая методика, рабочий importer/SQL/ACL/Publisher и workflow не изменены.

## Границы

AD01–AD08 — синтетические unit, включая настоящий legacy XLSX и mapped CSV. Без подключения реальных источников или рабочей БД. Локально NOT RUN; итог зависит от CI на точном HEAD. Общая унификация семантики API и файловых поставщиков, повторная DB интеграция, raw storage, B12, Issue #23/PR #27, operational D2–D4/Worker, production остаются OPEN. Benchmark PR #36 сохранён полностью; его 155.684 s overhead отмечен отдельно, настройки CI не менялись. Не merge, не TEAM_ACCEPTED.
