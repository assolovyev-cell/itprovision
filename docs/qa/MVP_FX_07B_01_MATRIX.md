# D2 • критерии, зафиксированные до первого запуска

| ID | Синтетический вход | Ожидание |
|---|---|---|
| RP01 | Повтор идентичного снимка и времени | Совпадают результат и SHA-256 |
| RP02 | 0.0149 × 92.123450, наценка 25%, floor до копеек | Курс 92.1234, закупка 1.37, цена 1.71, отчёт Pricing без изменений |
| RP03 | Нет суммы или решения, несовпадение предложения | NO_CALCULATION без цены |
| RP04 | По очереди пропуск и возраст ровно TTL каждого из пяти входов | INCOMPLETE с указанием входа |
| RP05 | Две точки, разрыв или неизвестный max_gap | Отдельная причина recovery_stability |
| RP06 | Выброс курса | unstable_market, предпросмотр не готов |
| RP07 | Стабильный рынок, MANUAL | PREVIEW_READY, исходный снимок неизменен, полномочий нет |
| RP08 | Замена версии зависимости | Новый digest и конфликт fence |
| RP09 | Нет отдельного срока, политики или применимости | Нет автоматического допуска или общего TTL |
| RP10 | Три цели, у второй нет решения | Две готовые, независимый отказ второй |

## Результаты

RP01–RP10 прошли. RP02 дал ровно 92.1234, 1.37 и 1.71. RP04 проверил 15 комбинаций пропуска, истечения и времени из будущего. RP05 вернул insufficient_market_observations, coverage_policy_unconfirmed и market_coverage_gap. RP06 выявил также превышение порога роста относительно другого anchor. RP07 сохранил обе причины отсутствия допуска. RP10 вернул PREVIEW_READY, NO_CALCULATION, PREVIEW_READY в исходном порядке целей 42–44.

Обе дополнительные проверки прошли. Прямой валютный вход сохраняет fx_market_policy_not_confirmed. При чужом векторе и отсутствии срока цены виден также просроченный остаток.

### Журнал выделенного запуска

~~~text
test_direct_fx_remains_blocked (tests.test_fx_recovery_preview.RecoveryTests.test_direct_fx_remains_blocked) ... ok
test_rp01_repeat (tests.test_fx_recovery_preview.RecoveryTests.test_rp01_repeat) ... ok
test_rp02_real_pricing (tests.test_fx_recovery_preview.RecoveryTests.test_rp02_real_pricing) ... ok
test_rp03_missing (tests.test_fx_recovery_preview.RecoveryTests.test_rp03_missing) ... ok
test_rp04_expiry (tests.test_fx_recovery_preview.RecoveryTests.test_rp04_expiry) ... ok
test_rp05_coverage (tests.test_fx_recovery_preview.RecoveryTests.test_rp05_coverage) ... ok
test_rp06_unstable (tests.test_fx_recovery_preview.RecoveryTests.test_rp06_unstable) ... ok
test_rp07_read_only (tests.test_fx_recovery_preview.RecoveryTests.test_rp07_read_only) ... ok
test_rp08_version (tests.test_fx_recovery_preview.RecoveryTests.test_rp08_version) ... ok
test_rp09_no_defaults (tests.test_fx_recovery_preview.RecoveryTests.test_rp09_no_defaults) ... ok
test_rp10_independent (tests.test_fx_recovery_preview.RecoveryTests.test_rp10_independent) ... ok
test_unrelated_vector_and_partial_expiry (tests.test_fx_recovery_preview.RecoveryTests.test_unrelated_vector_and_partial_expiry) ... ok

----------------------------------------------------------------------
Ran 12 tests in 0.036s

OK
~~~
