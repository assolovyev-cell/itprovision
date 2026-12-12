# G1-F51-01 — разрешение на подготовку SQL-кандидата
12.12.2026. Получено от владельца в текущем чате (дословно):

> Разрешаю подготовить отдельный SQL-кандидат G1-F51-01 на основе Storage Design 1.0 и программу испытаний PostgreSQL 16. Только статическая подготовка вне Migration Runner. SQL, миграции, Docker, CI и испытания не запускать. Продолжить по Governance 2.0.

Это передача решения ChatGPT, не независимая подпись и не формальный OWNER_APPROVAL.json Task Exchange.
Основание: G1-F51-R01, Issue #41, Storage Design 1.0, commit 28bcf1ce22b9c46e6f44691ea1440eec8e8a5e42.
Разрешён только статический текст кандидата и программа испытаний. Ни одна SQL-команда, включая read-only inventory, parser/runtime gate, DDL, миграции, grants, Docker, CI или тесты, не выполняется на данном этапе. Рабочий Backend, Migration Runner, роли, данные и deployment не меняются.
