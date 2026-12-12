# MVP-MATCH-01 — ложные конфликты GTIN

Issue #39. База PR #38 7c6f44c2ce16ad9ec05fcb5056cae2b2eeaae4c2. Выполнено ChatGPT вместо Codex по поручению владельца. L2. Независимая архитектурная проверка отложена; не CLAIM Task Exchange.

## Дефект и исправление

evaluate_candidate при любой паре разных валидных GTIN возвращал 0.90000. В run_matching перебираются master-кандидаты, поэтому даже несвязанный товар мог стать review. Это противоречит существующему принципу отдельного master при слабом совпадении. Теперь прежняя оценка независимых признаков вынесена в _score_without_gtin; конфликт разных GTIN сохраняет 0.90000, только если независимая оценка достигает действующего REVIEW_THRESHOLD. В остальных случаях остаётся слабая оценка и feature gtin_conflict. Равный GTIN, MPN/бренд, name thresholds, исходная неокруглённая name_similarity, AUTO_THRESHOLD/REVIEW_THRESHOLD/MIN_MARGIN, top selection, SQL/транзакции и ручные связи не изменены. Для аудита алгоритм 0.4.1; это не номер релиза проекта. Не выполняется автоматическое пересопоставление существующих решений.

## Испытания

MA01–MA08 в tests/test_matching_gtin_scope.py. Матрица: MA01 несвязанные GTIN — weak; MA02/03 MPN + бренд или неполный/конфликтующий бренд — review; MA04 model + brand — review; MA05 name review — conflict; MA06 равный GTIN — старые правила; MA07 невалидный/отсутствующий GTIN — старые правила; MA08 100 слабых кандидатов и реальный конфликт. Один тест MA08 использует чистый evaluator, не run_matching. Старые тесты остаются. Локально NOT RUN; фактический CI отдельно. Команда python -m unittest -v tests.test_matching_gtin_scope tests.test_matching. 

## Контрольная точка

Обновлён MVP_RELEASE_BLOCKERS.md append-only с точными HEAD, CI, ограничениями, последовательностью интеграции. Не закрыты Issue #23/PR #27, operational D2–D4, Worker, F5.1, DB raw, real sources, Publisher, real performance, UI, Creatium, production. Не изменены SQL, миграции, ACL, workflow и финансовые формулы. Нет merge, TEAM_ACCEPTED или нового production статуса.
