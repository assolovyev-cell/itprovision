# Documentation Reconciliation 2.9

**Дата:** 2026-12-06  
**База:** Documentation Baseline 2.8  
**Рабочая версия кода:** ITProvision 0.7.1-dev  
**Статус:** требования и кодовая структура синхронизированы; runtime verification pending.

## Причина обновления

После Baseline 2.8 пользователь выбрал вариант Б: единый справочник категорий ITProvision, независимый от категорий поставщиков. Это уточнение зафиксировано ADR-022 и внесено в план 0.7.1.

## Изменения документации

- Добавлен ADR-022 «Единый справочник категорий ITProvision для витрины».
- `master_categories` определён как общая таксономия магазина.
- `supplier_category_mappings` связывает категории разных поставщиков с общей категорией ITProvision.
- `master_product_categories` сохраняет ручные назначения и исключения.
- Publisher использует объединение ручных назначений и активных supplier-category mappings.
- `publish_enabled` управляет допуском категории в витрину.
- Обновлены PROJECT_REQUIREMENTS FR-10/FR-10.1, ARCHITECTURE, PUBLISHER, CREATIUM, DATABASE_SCHEMA, MIGRATIONS_HISTORY, ROADMAP, MODULE_READINESS, CURRENT_STATE, TEST_REPORT, RELEASE_STATUS и NEXT_CHAT_INSTRUCTIONS.
- `.txt` зеркала синхронизированы с `.md`.

## Изменения реализации 0.7.1-dev

- Migration 010 создаёт `master_categories`, `master_product_categories`, `supplier_category_mappings`, `publisher_settings`, `connector_requests`.
- Добавлены API endpoints для управления master categories и supplier category mappings.
- Creatium datasets: `products`, `categories`, `product_properties`.
- Публикация ограничена доступным для заказа предложением, свежим положительным доступным остатком и разрешённой master category.
- `request` определяется только после допуска товара; `pending` отделён от `request`.

## Статусы проверок

- 14/14 unit-тестов `tests/test_creatium_connector.py` — пройдены.
- `py_compile` / `compileall` — пройдены.
- `tools_check_encoding.py` — OK.
- Compose YAML parsing — OK.
- Доступные unit-модули прошли по отдельности, кроме `test_supplier_registry` из-за отсутствующей APScheduler в среде подготовки.
- Docker/PostgreSQL integration и реальное подключение из Creatium — не запускались.

## Открытые вопросы

- Подтвердить миграцию 010 и все Publisher SQL на PostgreSQL.
- Проверить API-table import в кабинете Creatium, включая поддерживаемые HTTP headers и HMAC.
- Получить ограничения на объём ответа, частоту и тайм-ауты от поддержки.
- Определить собственное хранилище изображений и версионирование URL отдельным этапом.

## Итог

Baseline 2.9 заменяет 2.8 как текущую точку документации. Кодовая ветка 0.7.1-dev не считается завершённым релизом до полного Docker/PostgreSQL прогона и реальной проверки Creatium.
