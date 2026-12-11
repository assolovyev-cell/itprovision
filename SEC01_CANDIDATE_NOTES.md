# ITProvision 0.7.1-dev — кандидат audit4-sec01
Дата: 2026-12-08. Статус: локальная реализация и частичная приёмка, NOT READY. Production не утверждён.

## Архитектурный preflight
Исходный audit3: SHA-256 d60ae7c2b25c3c4fd33fb5c6b761c930f74d9df8111b81a3200e1855b79bb0d3.
Engineering Team 1.2: aebff41b19ef31c20f6e4f4cb4bfb62f016146b9507fe535cc7390a071195496; ZIP CRC OK.
Interim 2.15.1 SEC-01: 149900ced0af39ec34b6332917e188537822fb3198642d5c67122d347ca54972; ZIP CRC OK.
Спецификация в исходном архиве помечена draft, но владелец явно утвердил её в чате. Исторический архив не переписывается. Старые CURRENT_STATE/NEXT_CHAT_INSTRUCTIONS описывали состояние до audit3; настоящий отчёт актуализирует статус только для кандидата. Git commit/tag отсутствует.

## Реализация
- public_properties.py: конфигурационный кандидат реестра (21 атрибут), NFC/casefold, точные aliases, строгая валидация, default deny, исключение конфликтующих и невалидных значений, безопасный Markdown, диагностический код без raw values.
- creatium_connector.py: единая проекция; актуальная запись контента определяется SQL ORDER BY updated_at DESC,id DESC; dataset product_properties повторно использует результат _product_rows для своего запроса. Для прямого внутреннего вызова _property_rows сохраняется отдельная выборка с тем же правилом и тем же нормализатором. Публичный контракт колонок не изменён; приватный промежуточный ключ не отдаётся в products.
- tests/test_public_property_security.py: 19 тестов, включая реальные файлы и 9 первоначальных контрактных тестов.
- tests/postgres_integration.py: добавлен HTTP/HMAC canary-тест двух наборов; штатный импорт проверяет каждый найденный профиль вместо одного. Для stock-only H3C и servers_stock проверяется отсутствие цен и наличие записей остатков; для ценовых прайсов сохраняется проверка RUB и валютной конверсии отдельно по профилям.
- SQL migrations 001–010, Pricing, Matching, Worker, Scheduler, адаптеры, Compose, Dockerfile не менялись. Код base/audit3 не перезаписывался.

## Реальные данные (без вывода содержимого)
| Профиль | Товары/offer/content | Остатки | Цены | Raw properties | Known | Accepted | Rejected unknown | Rejected validation |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| h3c | 109 | 109 | 0 | 233 | 0 | 0 | 233 | 0 |
| servers_stock | 18 | 21 | 0 | 108 | 36 | 23 | 72 | 13 |
Файлы имеют структуру наличия, не цен. H3C: 6 пропущенных строк-шапок категорий. Склад: 0 пропусков. Фактический FULL_SYNC в PostgreSQL ещё не выполнен. Складские количественные остатки могут быть NULL: наличие маркером не преобразуется в вымышленное количество. Никаких изменений допуска к публикации.
Реальный H3C даёт описание и аналоги, поэтому все свойства исключены. Склад даёт составные характеристики, которые нельзя автоматически интерпретировать как объём/ёмкость. Непроверенные aliases за пределами утверждённого стартового перечня не добавлены. Включение начального реестра в production требует сверки на всех источниках, включая OCS, 3Logic, SoftTroni; числовые единицы, enum-наборы и предел 120 символов — консервативные реализационные решения кандидата, нуждающиеся в проверке владельцем. Произвольный секрет, выглядящий как корректное текстовое название модели, нельзя гарантированно распознать автоматически; отдельные публичные поля title/image/brand и другие пути вне scope SEC-01 требуют дальнейшего аудита. H3C может быть и брендом оборудования, и внутренним поставщиком; не считать все совпадения имени признаком утечки без контекста.

## Матрица SEC-01 (локальный уровень; PostgreSQL ещё NOT RUN)
| ID | Проверка | Статус |
|---|---|---|
| 001–002 | CPU/RAM positive | PASS mock contract |
| 003–007 | unknown / supplier / prices / IDs / secrets | PASS synthetic fixtures |
| 008–011 | markup, URL/email, длина, типы | PASS unit |
| 012–013 | duplicates / conflicts | PASS unit |
| 014–015 | выбор одной записи и tie-break | PASS mock/SQL text; DB NOT RUN |
| 016–018 | parity, unpublished, other product | parity/unpublished PASS mock; other product DB NOT RUN |
| 019 | filters/sort and private projection | PASS mock |
| 020–022 | malformed JSON, NFC, exact aliases | PASS unit; multi-supplier DB NOT RUN |
| 023 | full HTTP response with HMAC | test added, NOT RUN |
| 024 | regression actual sources | H3C/servers_stock PASS adapter/projection; OCS actual, 3Logic, SoftTroni NOT RUN |

## Локальные команды и результаты
- `ITPROVISION_PRICE_DIR=/mnt/data python -m unittest discover -s tests -t . -p 'test_*.py' -v`: exit 1, Ran 165, one loader error: missing APScheduler; 2 skipped subtests (3Logic, SoftTroni), no assertion failures.
- Явный список всех доступных test_*.py, исключён только test_supplier_registry: exit 0, Ran 164, OK (skipped=2). Один real-file test содержит 2 skipped subtests; 163 остальных test cases прошли, а два доступных subtests real-file test прошли. Не считать 164 безусловными PASS.
- SEC-01: 19 тестов PASS, включая два фактических XLSX в одном тесте. Фокусный набор с файловыми тестами: Ran 32, OK (skipped=2).
- compileall exit 0; encoding checker ADR-016 exit 0; YAML parse трёх Compose PASS. YAML parse не Docker Compose config.
- Docker Engine, psql/postgres и psycopg отсутствуют в текущей среде; Docker build, healthchecks, PostgreSQL integration, повторный Migration 010 Deep Audit, полный HTTP retest NOT RUN. Предыдущий audit3 (23 PASS + 2 SAFE_BLOCK) не выдаётся за результат нового кандидата.

## Решение
SEC-01 остаётся OPEN до выполнения обязательного полного Docker/PostgreSQL регрессионного и security retest. SEC-02 (.env.test) не изменён, не входит в текущий scope; остаётся открытым. Реальный Creatium, backup/restore, нагрузка, Git provenance и реальные прайсы 3Logic/SoftTroni не закрыты. Роли Engineering Team использованы как последовательные проверки одной модели, не как независимые агенты. Рекомендация: запустить приложенный изолированный комплект, получить логи, затем принять решение о дальнейшей приёмке. Не сливать в main и не присваивать production-статус.
