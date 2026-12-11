# HTTP API

**Версия:** 1.0 · **Дата:** 2026-12-06
**Связан с:** ADR-019, ADR-010 · **Проверен:** релиз 0.6.4 · **Исправление D-03:** 0.6.4.1

## 1. Назначение

Внешний управляющий интерфейс к ядру. Панель 0.8.5 и оператор работают через API, а не через Python-контекст: `enqueue_manual_job`, `run_matching` и `run_pricing` перестают быть единственным способом управления.

## 2. Слои

| Слой | Файл | Зависимости | Ответственность |
|---|---|---|---|
| Базовый | `api_core.py` | только стандартная библиотека | пароли, токены, роли, маскирование секретов, пагинация, формат ошибок, ограничение частоты |
| Предметный | `api_service.py` | psycopg | операции над PostgreSQL: пользователи, поставщики, расписания, задания, журнал, каталог, мониторинг |
| HTTP | `api.py` | FastAPI | маршруты, зависимости аутентификации, обработчики ошибок, CORS, логирование |
| Утилита | `create_api_user.py` | psycopg | создание пользователя из командной строки |

Ядро не меняется: API вызывает существующие операции — `supplier_registry`, `worker.enqueue_manual_job`, `matching.run_matching`, `pricing.run_pricing`.

## 3. Аутентификация и роли

| Свойство | Реализация |
|---|---|
| Вход | `POST /api/v1/auth/token` — логин и пароль |
| Токен | HMAC-SHA256: payload `{sub, role, iat, exp, jti}` + подпись от `API_TOKEN_SECRET` |
| Срок токена | 8 часов (`api_core.TOKEN_TTL_SECONDS`) |
| Хранение пароля | PBKDF2-HMAC-SHA256, 240 000 итераций, индивидуальная соль |
| Состояние сессий | не хранится; отзыв пользователя — через `is_active` в `api_users` |
| Роль `admin` | управление поставщиками, подключениями, расписаниями |
| Роль `operator` | просмотр, запуск заданий, сопоставление и цены |
| Проверка роли | `admin` удовлетворяет требованию `operator`, наоборот — нет |

Пользователи создаются утилитой: значение пароля по умолчанию отсутствует намеренно.

## 4. Ресурсы

| Метод и путь | Роль | Назначение |
|---|---|---|
| `POST /api/v1/auth/token` | — | вход, выдача токена |
| `GET /api/v1/me` | operator | текущий пользователь и права |
| `GET /api/v1/suppliers` | operator | список поставщиков с фильтрами и пагинацией |
| `POST /api/v1/suppliers` | admin | создать поставщика |
| `GET /api/v1/suppliers/{id}` | operator | карточка поставщика |
| `PATCH /api/v1/suppliers/{id}` | admin | изменить поставщика |
| `PATCH /api/v1/suppliers/{id}/connection` | admin | подключение и ссылка на секрет |
| `GET /api/v1/suppliers/{id}/schedule` | operator | настройки расписания |
| `PUT /api/v1/suppliers/{id}/schedule` | admin | задать расписание |
| `POST /api/v1/suppliers/{id}/sync` | operator | поставить FULL_SYNC в очередь |
| `POST /api/v1/suppliers/{id}/match` | operator | запустить сопоставление |
| `POST /api/v1/suppliers/{id}/pricing` | operator | пересчитать цены поставщика |
| `GET /api/v1/jobs` | operator | задания: статус, попытки, lease, heartbeat |
| `GET /api/v1/jobs/{id}` | operator | детали задания |
| `POST /api/v1/jobs/{id}/cancel` | operator | отменить ожидающее задание |
| `GET /api/v1/sync-runs` | operator | журнал запусков синхронизации |
| `GET /api/v1/products` | operator | master-карточки |
| `GET /api/v1/products/{id}` | operator | карточка, цены, решения сопоставления |
| `GET /api/v1/products/{id}/matches` | operator | история решений сопоставления |
| `GET /api/v1/monitoring` | operator | Scheduler, Worker, очередь, счётчики |
| `GET /api/v1/health` | — | проверка живости службы |

Документация OpenAPI доступна по `/openapi.json` и `/docs`.

## 5. Формат ошибок

Единый конверт для всех ответов:

`@
{"error": {"code": "job_already_active", "message": "...", "details": {...}}}
`@

| Код | Статус | Когда |
|---|---|---|
| `unauthorized` | 401 | токен отсутствует, повреждён или истёк |
| `invalid_credentials` | 401 | неверный логин или пароль |
| `forbidden` | 403 | недостаточная роль |
| `not_found`-класс (`supplier_not_found`, `job_not_found`, `product_not_found`, `user_not_found`) | 404 | объект не найден |
| `validation_error`, `invalid_pagination`, `invalid_schedule_mode` | 422 | некорректные параметры |
| `job_already_active`, `job_not_cancellable`, `supplier_not_active` | 409 | конфликт состояния |
| `rate_limited` | 429 | превышена частота запуска заданий |
| `internal_error` | 500 | непредвиденная ошибка службы |

## 6. Безопасность

- ссылка на секрет наружу не отдаётся: в ответе только тип (env/file), значение не возвращается;
- открытый пароль и открытый секрет не принимаются: только ссылки `env:` и `file:` (ADR-018);
- CORS — явный список `API_CORS_ORIGINS`; пустое значение — CORS выключен;
- ограничение частоты запуска заданий: `API_RATE_LIMIT_EVENTS` событий за `API_RATE_LIMIT_WINDOW_SECONDS` секунд на пользователя;
- каждый запрос логируется: метод, путь, статус, длительность, пользователь;
- порт API не публикуется наружу — доступ из внутренней сети Compose или через обратный прокси;
- `@API_TOKEN_SECRET` в продакшене обязателен: без него токены не выпускаются.

## 7. Запуск

`@
docker compose --profile app up -d api
docker compose --profile app logs -f api
`@

Создание пользователя (пароль вводится без отображения или берётся из `API_USER_PASSWORD`):

`@
python create_api_user.py admin --role admin
`@

Пример запроса:

`@
curl -X POST http://127.0.0.1:8000/api/v1/auth/token -H "Content-Type: application/json" -d "{"username":"admin","password":"..."}"
`@

## 8. Тесты

| Набор | Где | Охват | Статус |
|---|---|---|---|
| `tests/test_api_core.py` | 23 unit-теста | пароли, токены, роли, маскирование, пагинация, частота | пройдены в среде сверки |
| T-01…T-10 | `tests/postgres_integration.py` | HTTP-уровень: вход, роли, CRUD поставщиков, скрытие секретов, очередь, отмена, мониторинг, OpenAPI | выполняются в Docker, где доступен FastAPI |

## 9. Границы версии

- поддерживается только тип задания `FULL_SYNC`; `PRICE_SYNC`, `STOCK_SYNC`, `CONNECTION_CHECK` не реализованы;
- сопоставление и расчёт цен выполняются синхронно внутри запроса;
- журнал запросов ведётся в логах службы: отдельной таблицы аудита нет (риск R13);
- TLS терминируется на обратном прокси: сам uvicorn работает во внутренней сети (риск R14);
- пользователей API создаёт утилита: управление пользователями через HTTP не предусмотрено.


## 10. API Publisher и Creatium (0.7.1-dev)

| Метод и путь | Роль/авторизация | Назначение |
|---|---|---|
| `GET /api/v1/categories` | operator | список единого справочника категорий и число назначенных товаров |
| `POST /api/v1/categories` | admin | создать категорию мастер-каталога |
| `PATCH /api/v1/categories/{id}` | admin | изменить категорию и `publish_enabled` |
| `GET /api/v1/suppliers/{id}/category-mappings` | operator | список категорий поставщика и их master mapping |
| `PUT /api/v1/suppliers/{id}/category-mappings` | admin | полностью заменить набор сопоставлений категорий поставщика |
| `PUT /api/v1/products/{id}/categories` | admin | полностью заменить набор ручных категорий мастер-товара |
| `GET /api/v1/publisher/settings` | operator | состояние Publisher и валюта |
| `PUT /api/v1/publisher/settings` | admin | включить/выключить Publisher и выбрать валюту |
| `GET /api/v1/publisher/products/{id}/eligibility` | operator | диагностика допуска и причины исключения |
| `POST /creatium/connector/{dataset}` | отдельный статический token; опционально HMAC | read-only импорт таблицы Creatium |

Creatium datasets: `products`, `categories`, `product_properties`. Заголовок `X-ITProvision-Token` обязателен. Если задан `CREATIUM_CONNECTOR_HMAC_SECRET`, требуется `X-ITProvision-Signature` — hex HMAC-SHA256 исходного тела запроса.
