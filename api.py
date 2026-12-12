"""HTTP API ITProvision 0.7.1-dev.

Тонкий слой над api_core (аутентификация, роли, пагинация, ошибки) и
api_service (предметные операции над PostgreSQL). Бизнес-логика ядра не
дублируется: API вызывает существующие операции реестра, очереди,
сопоставления и ценообразования.

Требования плана: docs/00_MASTER/DEV_PLAN_0.7.1.md, Publisher / Creatium connector.
"""
from __future__ import annotations

import logging
import os
import re
import time
import asyncio
import hashlib
import hmac
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

import api_core
import api_service
from api_core import ApiError
from import_profile import ImportProfile, MAX_BYTES
from finance_profiles import CompanyProfile, SupplierProfile

LOG = logging.getLogger("itprovision.api")

API_VERSION = "0.7.1-dev"
ROLE_ADMIN = api_core.ROLE_ADMIN
ROLE_OPERATOR = api_core.ROLE_OPERATOR


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


# Explicit numeric bounds keep a typo from silently disabling protection or
# allocating unbounded limiter/body state. Existing defaults are unchanged.
_SECURITY_MAX = {"API_LOGIN_LIMIT": 120, "CREATIUM_RATE_LIMIT": 1200,
                 "CREATIUM_MAX_BODY_BYTES": 10_000_000, "CREATIUM_CONCURRENCY": 32}


def security_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    if not raw.isascii() or not raw.isdecimal() or len(raw)>8:
        raise ValueError(f"Invalid security setting: {name}")
    value = int(raw)
    if not 1 <= value <= _SECURITY_MAX[name]:
        raise ValueError(f"Invalid security setting: {name}")
    return value


def token_secret() -> str:
    return str(os.environ.get("API_TOKEN_SECRET") or "")


def cors_origins() -> list[str]:
    raw = str(os.environ.get("API_CORS_ORIGINS") or "")
    return [item.strip() for item in raw.split(",") if item.strip()]


limiter = api_core.RateLimiter(_env_int("API_RATE_LIMIT_EVENTS", 10),
                                _env_int("API_RATE_LIMIT_WINDOW_SECONDS", 60))

from contextlib import asynccontextmanager
from starlette.concurrency import run_in_threadpool
from config_guard import assert_api_ready

@asynccontextmanager
async def lifespan(app):
    assert_api_ready()
    from db import assert_migrations_current
    assert_migrations_current()
    security_int("CREATIUM_MAX_BODY_BYTES", 1000000)
    from config_guard import environment
    if environment() == "production":
        # Uvicorn's default config does not guarantee application INFO logs.
        # Keep security request outcomes visible even with access logs disabled.
        if not LOG.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        LOG.propagate = False
    yield

app = FastAPI(
    lifespan=lifespan,
    title="ITProvision API",
    version=API_VERSION,
    description="Управление поставщиками, заданиями синхронизации и каталогом.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

login_source = api_core.RateLimiter(security_int("API_LOGIN_LIMIT", 10), 60)
login_account = api_core.RateLimiter(security_int("API_LOGIN_LIMIT", 10), 60)
connector_limit = api_core.RateLimiter(security_int("CREATIUM_RATE_LIMIT", 120), 60)
connector_slots = asyncio.Semaphore(max(1, security_int("CREATIUM_CONCURRENCY", 4)))

def source_key(request):
    return request.client.host if request.client else "unknown"

def check_rate(bucket, key):
    if not bucket.allow(key):
        raise ApiError("rate_limited", "Слишком много запросов", status=429)

async def bounded_body(request, limit):
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length)>12:
            raise ApiError("invalid_length", "Некорректный размер запроса", status=400)
        if int(length)>limit:
            raise ApiError("request_too_large", "Превышен размер запроса", status=413)
    body=bytearray()
    async for chunk in request.stream():
        if len(chunk)>limit-len(body):
            raise ApiError("request_too_large", "Превышен размер запроса", status=413)
        body.extend(chunk)
    return bytes(body)

bearer = HTTPBearer(auto_error=False)


# --- инфраструктура -----------------------------------------------------

def get_conn():
    from db import connect
    with connect() as conn:
        yield conn


def _unauthorized(message: str = "Требуется действительный токен") -> ApiError:
    return ApiError("unauthorized", message, status=401)


def get_current_user(request: Request,
                     credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                     conn=Depends(get_conn)) -> dict:
    """Аутентификация по подписанному токену + проверка активности пользователя."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized("Токен не передан")
    payload = api_core.decode_token(credentials.credentials, secret=token_secret())
    user = api_service.get_user(conn, payload.get("sub"))
    if user is None:
        raise _unauthorized("Пользователь не найден")
    if not user.get("is_active"):
        raise _unauthorized("Пользователь отключён")
    request.state.username = user["username"]
    request.state.role = user["role"]
    return {"username": user["username"], "role": user["role"]}


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if not api_core.has_role(user["role"], ROLE_ADMIN):
        raise ApiError("forbidden", "Недостаточно прав: требуется роль admin", status=403)
    return user


def require_operator(user: dict = Depends(get_current_user)) -> dict:
    if not api_core.has_role(user["role"], ROLE_OPERATOR):
        raise ApiError("forbidden", "Недостаточно прав: требуется роль operator или admin", status=403)
    return user


def _rate_guard(user: dict, action: str) -> None:
    key = f"{user['username']}:{action}"
    if not limiter.allow(key):
        raise ApiError("rate_limited",
                       "Слишком много запросов: подождите окно и повторите", status=429,
                       details={"action": action})


def _page(limit: int | None, offset: int | None) -> tuple[int, int]:
    return api_core.parse_pagination(limit, offset)


# --- обработка ошибок и логирование --------------------------------------

@app.exception_handler(ApiError)
async def handle_api_error(request: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content=jsonable_encoder(exc.to_dict()), headers={"Retry-After":"60"} if exc.status==429 else None)


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, exc: StarletteHTTPException):
    return JSONResponse(status_code=exc.status_code,
                        content={"error": {"code": "http_error", "message": str(exc.detail)}})


def _safe_validation_details(exc: RequestValidationError) -> list:
    """Убрать из ошибок исходный ввод: пароль не должен возвращаться клиенту."""
    details = []
    for item in exc.errors():
        clean = {"type": item.get("type", "validation_error"), "msg": "Некорректное значение"}
        details.append(clean)
    return details


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content=jsonable_encoder({
        "error": {
            "code": "validation_error",
            "message": "Некорректные параметры запроса",
            "details": _safe_validation_details(exc),
        }
    }))


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception):
    LOG.error("Необработанная ошибка API: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={
        "error": {"code": "internal_error", "message": "Внутренняя ошибка сервиса"}})


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.monotonic()
    is_login = request.method == "POST" and request.url.path == "/api/v1/auth/token"
    try:
        if is_login:
            check_rate(login_source, source_key(request))
        response = await call_next(request)
    except ApiError as exc:
        response = await handle_api_error(request, exc)
    except Exception as exc:
        # Starlette's outer ServerErrorMiddleware re-raises after sending a
        # response. Catch here to keep arbitrary exception text out of ASGI logs.
        response = await handle_unexpected_error(request, exc)
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    LOG.info("%s %s -> %s за %s мс, пользователь=%s",
             request.method, getattr(request.scope.get("route"), "path", "/api/v1/auth/token" if is_login else "unknown"), response.status_code, duration_ms,
             "authenticated" if getattr(request.state, "username", None) else "-")
    return response


# --- модели запросов -----------------------------------------------------

class TokenRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class SupplierCreate(BaseModel):
    code: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    adapter_code: str = Field(default="ocs", min_length=1, max_length=64)
    environment: str = Field(default="production", min_length=1, max_length=32)
    is_active: bool = True


class SupplierPatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    operational_status: str | None = None


class ConnectionPatch(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)
    auth_type: str | None = None
    secret_ref: str | None = Field(default=None, max_length=500)
    timeout_seconds: int | None = Field(default=None, ge=1, le=600)
    verify_tls: bool | None = None


class SchedulePut(BaseModel):
    schedule_mode: str = "MANUAL"
    interval_minutes: int | None = Field(default=None, ge=1, le=10080)
    cron_expression: str | None = Field(default=None, max_length=200)
    timezone: str = "UTC"
    enabled: bool = False
    job_timeout_seconds: int = Field(default=1800, ge=30, le=86400)
    max_attempts: int = Field(default=3, ge=1, le=10)
    retry_backoff_seconds: int = Field(default=30, ge=1, le=3600)


class CategoryCreate(BaseModel):
    code: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    parent_id: int | None = None
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool = True
    publish_enabled: bool = False
    sort_order: int = 100


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    parent_id: int | None = None
    description: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None
    publish_enabled: bool | None = None
    sort_order: int | None = None


class ProductCategoriesPut(BaseModel):
    category_ids: list[int] = Field(default_factory=list)


class SupplierCategoryMapping(BaseModel):
    supplier_category_external_id: str = Field(min_length=1, max_length=200)
    master_category_id: int
    is_active: bool = True


class SupplierCategoryMappingsPut(BaseModel):
    mappings: list[SupplierCategoryMapping] = Field(default_factory=list)


class PublisherSettingsPut(BaseModel):
    enabled: bool
    currency: str = Field(default="RUB", min_length=3, max_length=3)


# --- служебные ресурсы ----------------------------------------------------

@app.get("/api/v1/health", tags=["service"])
def health():
    return {"status": "ok", "version": API_VERSION,
            "time": datetime.now(timezone.utc).isoformat()}


@app.get("/api/v1/ready", tags=["service"])
def ready():
    from db import connect

    try:
        with connect() as conn:
            schema_ready = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version=%s",
                ("010_publisher_creatium.sql",),
            ).fetchone()
    except Exception as exc:
        # Do not expose connection details or credentials in readiness diagnostics.
        LOG.warning("Readiness DB check failed: %s", type(exc).__name__)
        raise ApiError("not_ready", "Сервис не готов", status=503) from None
    if not schema_ready:
        LOG.warning("Readiness: required migration is missing")
        raise ApiError("not_ready", "Сервис не готов", status=503)
    return {"status": "ready"}


@app.post("/api/v1/auth/token", tags=["auth"])
def issue_token(payload: TokenRequest, request: Request):
    """Вход по логину и паролю: возвращает подписанный токен."""
    check_rate(login_account, hashlib.sha256(payload.username.encode()).hexdigest())
    from db import connect
    with connect() as conn:
        user = api_service.authenticate_user(conn, payload.username, payload.password)
        if user is None:
            raise ApiError("invalid_credentials", "Неверный логин или пароль", status=401)
        api_service.touch_login(conn, user["id"])
        token = api_core.issue_token(user["username"], user["role"], secret=token_secret())
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": api_core.TOKEN_TTL_SECONDS,
            "role": user["role"],
        }

@app.get("/api/v1/me", tags=["auth"])
def current_user(user: dict = Depends(get_current_user)):
    """Текущий пользователь и его права."""
    return {"username": user["username"], "role": user["role"],
            "permissions": {"admin": api_core.has_role(user["role"], ROLE_ADMIN),
                            "operator": api_core.has_role(user["role"], ROLE_OPERATOR)}}


# --- поставщики ----------------------------------------------------------

def _require_finance_schema(conn):
    from finance_profiles import finance_schema_available
    if not finance_schema_available(conn):
        raise ApiError("finance_schema_not_available", "Финансовая схема недоступна", status=503)


def _require_finance_supplier(conn, supplier_id):
    if not conn.execute("SELECT id FROM suppliers WHERE id=%s", (supplier_id,)).fetchone():
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)


def _write_tax_profile(conn, scope, profile, user):
    from finance_profiles import append_profile
    _require_finance_schema(conn)
    try:
        append_profile(conn, scope, profile, user["username"])
    except ValueError as exc:
        raise ApiError("tax_profile_version_conflict", str(exc), status=409) from exc
    return {"scope": scope, "version": profile.version}


@app.get("/api/v1/finance/tax-profile", tags=["finance"])
def company_tax_profiles(user: dict = Depends(require_admin), conn=Depends(get_conn)):
    from finance_profiles import get_profile_history
    _require_finance_schema(conn)
    return {"versions": get_profile_history(conn, "company")}


@app.post("/api/v1/finance/tax-profile", status_code=201, tags=["finance"])
def add_company_tax_profile(payload: CompanyProfile, user: dict = Depends(require_admin), conn=Depends(get_conn)):
    return _write_tax_profile(conn, "company", payload, user)


@app.get("/api/v1/suppliers/{supplier_id}/tax-profile", tags=["finance"])
def supplier_tax_profiles(supplier_id: int, user: dict = Depends(require_admin), conn=Depends(get_conn)):
    from finance_profiles import get_profile_history
    _require_finance_supplier(conn, supplier_id)
    _require_finance_schema(conn)
    return {"versions": get_profile_history(conn, f"supplier:{supplier_id}")}


@app.post("/api/v1/suppliers/{supplier_id}/tax-profile", status_code=201, tags=["finance"])
def add_supplier_tax_profile(supplier_id: int, payload: SupplierProfile,
                             user: dict = Depends(require_admin), conn=Depends(get_conn)):
    _require_finance_supplier(conn, supplier_id)
    return _write_tax_profile(conn, f"supplier:{supplier_id}", payload, user)


class FinancialPreview(BaseModel):
    manual_price: Decimal | None = Field(default=None, gt=0, lt=10**14, max_digits=16, decimal_places=2)


@app.post("/api/v1/products/{master_id}/finance-preview", tags=["finance"])
def finance_preview(master_id: int, payload: FinancialPreview,
                    user: dict = Depends(require_admin), conn=Depends(get_conn)):
    from finance_pricing import financial_decision
    from pricing import _load_candidates
    _require_finance_schema(conn)
    if not conn.execute("SELECT id FROM master_products WHERE id=%s", (master_id,)).fetchone():
        raise ApiError("product_not_found", "Товар не найден", status=404)
    now = datetime.now(timezone.utc)
    _, meta = _load_candidates(conn, master_id, now)
    decision, offers = financial_decision(conn, master_id, meta, now, manual_price=payload.manual_price)
    return {"master_id": master_id, "status": "qualified" if decision else "blocked",
            "price": str(decision["retail"]) if decision else None,
            "offer_id": decision["candidate"].offer_id if decision else None, "offers": offers}


@app.get("/api/v1/products/{master_id}/fx-diagnostics", tags=["finance"])
def fx_diagnostics(master_id: int, user: dict = Depends(require_admin), conn=Depends(get_conn)):
    from finance_pricing import financial_decision
    from pricing import _load_candidates
    if not conn.execute("SELECT id FROM master_products WHERE id=%s", (master_id,)).fetchone():
        raise ApiError("product_not_found", "Товар не найден", status=404)
    now = datetime.now(timezone.utc)
    _, meta = _load_candidates(conn, master_id, now)
    _, evidence = financial_decision(conn, master_id, meta, now)
    return {"master_id": master_id, "market_admission": "NOT_CONFIRMED",
            "currency_price_release": False,
            "offers": [{"offer_id": row["offer_id"], "original_price": row.get("original_price"),
                        "fx_reference": row.get("fx_reference"),
                        "source_snapshot": row.get("source_snapshot"), "blocks": row["blocks"]}
                       for row in evidence]}


@app.get("/api/v1/suppliers", tags=["suppliers"])
def list_suppliers(limit: int | None = Query(default=None, ge=1, le=api_core.MAX_PAGE_SIZE),
                   offset: int | None = Query(default=None, ge=0),
                   is_active: bool | None = None,
                   operational_status: str | None = None,
                   search: str | None = Query(default=None, max_length=200),
                   user: dict = Depends(require_operator),
                   conn=Depends(get_conn)):
    page_limit, page_offset = _page(limit, offset)
    items, total = api_service.list_suppliers(conn, limit=page_limit, offset=page_offset,
                                               is_active=is_active,
                                               operational_status=operational_status, search=search)
    return api_core.page_payload(items, total, page_limit, page_offset)


@app.post("/api/v1/suppliers", status_code=201, tags=["suppliers"])
def create_supplier(payload: SupplierCreate, user: dict = Depends(require_admin),
                    conn=Depends(get_conn)):
    """Создать поставщика. Требуется роль admin."""
    return api_service.create_supplier(conn, code=payload.code, name=payload.name,
                                       adapter_code=payload.adapter_code,
                                       environment=payload.environment,
                                       is_active=payload.is_active)


@app.get("/api/v1/suppliers/{supplier_id}", tags=["suppliers"])
def get_supplier(supplier_id: int, user: dict = Depends(require_operator),
                 conn=Depends(get_conn)):
    supplier = api_service.get_supplier(conn, supplier_id)
    if supplier is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    return supplier


@app.patch("/api/v1/suppliers/{supplier_id}", tags=["suppliers"])
def patch_supplier(supplier_id: int, payload: SupplierPatch, user: dict = Depends(require_admin),
                   conn=Depends(get_conn)):
    """Изменить поставщика. Требуется роль admin."""
    return api_service.update_supplier(conn, supplier_id, name=payload.name,
                                       is_active=payload.is_active,
                                       operational_status=payload.operational_status)


class AvailabilityProfilePut(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    columns: dict[str, dict[str, list[str | None]]]


def _availability_profile_row(conn, supplier_id, *, lock=False):
    row = conn.execute("SELECT adapter_code,config FROM suppliers WHERE id=%s"
                       + (" FOR UPDATE" if lock else ""), (supplier_id,)).fetchone()
    if row is None:
        raise ApiError("supplier_not_found", "Поставщик не найден", status=404)
    if row["adapter_code"] != "file_price":
        raise ApiError("invalid_availability_profile", "Профиль применим к файловым поставщикам", status=422)
    return row["config"] or {}


@app.get("/api/v1/suppliers/{supplier_id}/availability-profile", tags=["suppliers"])
def get_availability_profile(supplier_id: int, user: dict = Depends(require_admin),
                             conn=Depends(get_conn)):
    config = _availability_profile_row(conn, supplier_id)
    return {"profile": config.get("profile"), "override": config.get("availability_profile")}


@app.put("/api/v1/suppliers/{supplier_id}/availability-profile", tags=["suppliers"])
def put_availability_profile(supplier_id: int, payload: AvailabilityProfilePut,
                             user: dict = Depends(require_admin), conn=Depends(get_conn)):
    from availability import validate_profile
    from db import jsonb
    config = _availability_profile_row(conn, supplier_id, lock=True)
    override = payload.model_dump()
    try:
        validate_profile(config.get("profile"), override)
    except ValueError as exc:
        raise ApiError("invalid_availability_profile", str(exc), status=422) from exc
    current = config.get("availability_profile")
    if current and current["version"] == override["version"] and current != override:
        raise ApiError("availability_version_conflict", "Укажите новую версию словаря", status=409)
    conn.execute("UPDATE suppliers SET config=jsonb_set(config,'{availability_profile}',%s),updated_at=now() WHERE id=%s",
                 (jsonb(override), supplier_id))
    return {"profile": config.get("profile"), "override": override}


@app.get("/api/v1/suppliers/{supplier_id}/import-profile", tags=["suppliers"])
def get_import_profile(supplier_id: int, user: dict = Depends(require_admin), conn=Depends(get_conn)):
    return {"profile": _availability_profile_row(conn, supplier_id).get("import_profile")}


@app.put("/api/v1/suppliers/{supplier_id}/import-profile", tags=["suppliers"])
def put_import_profile(supplier_id: int, payload: ImportProfile, user: dict = Depends(require_admin),
                       conn=Depends(get_conn)):
    from db import jsonb
    config = _availability_profile_row(conn, supplier_id, lock=True)
    profile = payload.model_dump(mode="json")
    current = config.get("import_profile")
    if current and current.get("version") == payload.version and current != profile:
        raise ApiError("import_profile_version_conflict", "Укажите новую версию профиля", status=409)
    conn.execute("UPDATE suppliers SET config=jsonb_set(config,'{import_profile}',%s),updated_at=now() WHERE id=%s",
                 (jsonb(profile), supplier_id))
    return {"profile": profile}


@app.post("/api/v1/suppliers/{supplier_id}/import-preview", tags=["suppliers"])
async def preview_import(supplier_id: int, request: Request, user: dict = Depends(require_admin),
                         conn=Depends(get_conn)):
    from starlette.concurrency import run_in_threadpool
    from adapters.mapped_price import preview, preview_report
    config = _availability_profile_row(conn, supplier_id)
    if not config.get("import_profile"):
        raise ApiError("import_profile_required", "У поставщика отсутствует профиль импорта", status=422)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise ApiError("import_file_too_large", "Превышен размер файла", status=413)
        raw.extend(chunk)
    report = await run_in_threadpool(preview, bytes(raw), ImportProfile.model_validate(config["import_profile"]),
                                     "preview", str(config.get("shipment_city") or "Москва"))
    return jsonable_encoder(preview_report(report))


@app.patch("/api/v1/suppliers/{supplier_id}/connection", tags=["suppliers"])
def patch_connection(supplier_id: int, payload: ConnectionPatch, user: dict = Depends(require_admin),
                     conn=Depends(get_conn)):
    """Обновить подключение поставщика. В secret_ref передаётся только ссылка."""
    return api_service.update_connection(conn, supplier_id, base_url=payload.base_url,
                                         auth_type=payload.auth_type,
                                         secret_ref=payload.secret_ref,
                                         timeout_seconds=payload.timeout_seconds,
                                         verify_tls=payload.verify_tls)


@app.get("/api/v1/suppliers/{supplier_id}/schedule", tags=["suppliers"])
def get_schedule(supplier_id: int, user: dict = Depends(require_operator),
                 conn=Depends(get_conn)):
    return api_service.get_schedule(conn, supplier_id)


@app.put("/api/v1/suppliers/{supplier_id}/schedule", tags=["suppliers"])
def put_schedule(supplier_id: int, payload: SchedulePut, user: dict = Depends(require_admin),
                 conn=Depends(get_conn)):
    """Задать расписание поставщика. Требуется роль admin."""
    return api_service.put_schedule(conn, supplier_id, schedule_mode=payload.schedule_mode,
                                     interval_minutes=payload.interval_minutes,
                                     cron_expression=payload.cron_expression,
                                     timezone=payload.timezone, enabled=payload.enabled,
                                     job_timeout_seconds=payload.job_timeout_seconds,
                                     max_attempts=payload.max_attempts,
                                     retry_backoff_seconds=payload.retry_backoff_seconds)


@app.post("/api/v1/suppliers/{supplier_id}/sync", status_code=202, tags=["actions"])
def start_sync(supplier_id: int, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    """Поставить FULL_SYNC в очередь. Повтор в том же слоте вернёт то же задание."""
    _rate_guard(user, "sync")
    job = api_service.enqueue_job(conn, supplier_id, job_type="FULL_SYNC", actor=user["username"])
    return {"accepted": True, "job": job}


@app.post("/api/v1/suppliers/{supplier_id}/match", tags=["actions"])
def start_matching(supplier_id: int, limit: int | None = Query(default=None, ge=1, le=10000),
                   user: dict = Depends(require_operator), conn=Depends(get_conn)):
    """Запустить сопоставление карточек по явному запросу."""
    _rate_guard(user, "match")
    import matching
    result = matching.run_matching(limit=limit)
    return {"supplier_id": supplier_id, "result": jsonable_encoder(result)}


@app.post("/api/v1/suppliers/{supplier_id}/pricing", tags=["actions"])
def start_pricing(supplier_id: int, currency: str | None = Query(default=None, min_length=3, max_length=3),
                  user: dict = Depends(require_operator), conn=Depends(get_conn)):
    """Пересчитать цены по карточкам поставщика."""
    _rate_guard(user, "pricing")
    import pricing
    master_ids = api_service.supplier_master_ids(conn, supplier_id)
    if not master_ids:
        raise ApiError("no_master_products",
                       "У поставщика нет карточек, связанных с master-каталогом", status=409)
    result = pricing.run_pricing(master_product_ids=master_ids, currency=currency)
    return {"supplier_id": supplier_id, "master_products": len(master_ids),
            "result": jsonable_encoder(result)}


# --- задания -------------------------------------------------------------

@app.get("/api/v1/jobs", tags=["jobs"])
def list_jobs(limit: int | None = Query(default=None, ge=1, le=api_core.MAX_PAGE_SIZE),
              offset: int | None = Query(default=None, ge=0),
              status: str | None = None, supplier_id: int | None = None,
              job_type: str | None = None,
              user: dict = Depends(require_operator), conn=Depends(get_conn)):
    page_limit, page_offset = _page(limit, offset)
    items, total = api_service.list_jobs(conn, limit=page_limit, offset=page_offset,
                                          status=status, supplier_id=supplier_id, job_type=job_type)
    return api_core.page_payload(items, total, page_limit, page_offset)


@app.get("/api/v1/jobs/{job_id}", tags=["jobs"])
def get_job(job_id: str, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    return api_service.get_job(conn, job_id)


@app.post("/api/v1/jobs/{job_id}/cancel", tags=["jobs"])
def cancel_job(job_id: str, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    """Отменить ожидающее задание."""
    return api_service.cancel_job(conn, job_id)


# --- журнал и каталог ----------------------------------------------------

@app.get("/api/v1/sync-runs", tags=["journal"])
def list_sync_runs(limit: int | None = Query(default=None, ge=1, le=api_core.MAX_PAGE_SIZE),
                   offset: int | None = Query(default=None, ge=0),
                   supplier_id: int | None = None, status: str | None = None,
                   user: dict = Depends(require_operator), conn=Depends(get_conn)):
    page_limit, page_offset = _page(limit, offset)
    items, total = api_service.list_sync_runs(conn, limit=page_limit, offset=page_offset,
                                               supplier_id=supplier_id, status=status)
    return api_core.page_payload(items, total, page_limit, page_offset)


@app.get("/api/v1/products", tags=["catalog"])
def list_products(limit: int | None = Query(default=None, ge=1, le=api_core.MAX_PAGE_SIZE),
                  offset: int | None = Query(default=None, ge=0),
                  search: str | None = Query(default=None, max_length=200),
                  user: dict = Depends(require_operator), conn=Depends(get_conn)):
    page_limit, page_offset = _page(limit, offset)
    items, total = api_service.list_products(conn, limit=page_limit, offset=page_offset, search=search)
    return api_core.page_payload(items, total, page_limit, page_offset)


@app.get("/api/v1/products/{master_id}", tags=["catalog"])
def get_product(master_id: int, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    return api_service.get_product(conn, master_id)


@app.get("/api/v1/products/{master_id}/matches", tags=["catalog"])
def get_product_matches(master_id: int,
                        limit: int | None = Query(default=None, ge=1, le=api_core.MAX_PAGE_SIZE),
                        offset: int | None = Query(default=None, ge=0),
                        user: dict = Depends(require_operator), conn=Depends(get_conn)):
    page_limit, page_offset = _page(limit, offset)
    items, total = api_service.list_product_matches(conn, master_id, limit=page_limit, offset=page_offset)
    return api_core.page_payload(items, total, page_limit, page_offset)


# --- категории мастер-каталога и настройки витрины -----------------------

@app.get("/api/v1/categories", tags=["categories"])
def list_master_categories(user: dict = Depends(require_operator), conn=Depends(get_conn)):
    rows = conn.execute("""WITH product_category_map AS (
        SELECT master_product_id,category_id FROM master_product_categories
        UNION
        SELECT sp.master_product_id,scm.master_category_id
        FROM supplier_products sp JOIN supplier_category_mappings scm
          ON scm.supplier_id=sp.supplier_id AND scm.supplier_category_external_id=sp.category_external_id
          AND scm.is_active=TRUE
        WHERE sp.master_product_id IS NOT NULL AND sp.is_active=TRUE
      )
      SELECT c.id,c.code,c.name,c.parent_id,c.description,c.is_active,
        c.publish_enabled,c.sort_order,c.created_at,c.updated_at,
        COUNT(DISTINCT pcm.master_product_id) AS assigned_products
      FROM master_categories c LEFT JOIN product_category_map pcm ON pcm.category_id=c.id
      GROUP BY c.id ORDER BY c.sort_order,c.name,c.id""").fetchall()
    return [dict(row) for row in rows]


@app.post("/api/v1/categories", status_code=201, tags=["categories"])
def create_master_category(payload: CategoryCreate, user: dict = Depends(require_admin), conn=Depends(get_conn)):
    if not payload.name.strip():
        raise ApiError("invalid_category_name", "Название категории не может быть пустым", status=422)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,79}", payload.code):
        raise ApiError("invalid_category_code", "Код категории: 2–80 символов, латиница в нижнем регистре, цифры, дефис или подчёркивание", status=422)
    if conn.execute("SELECT 1 FROM master_categories WHERE code=%s", (payload.code,)).fetchone():
        raise ApiError("category_code_exists", "Категория с таким кодом уже существует", status=409)
    if payload.parent_id is not None and not conn.execute(
        "SELECT 1 FROM master_categories WHERE id=%s", (payload.parent_id,)).fetchone():
        raise ApiError("parent_category_not_found", "Родительская категория не найдена", status=404)
    row = conn.execute("""INSERT INTO master_categories
        (code,name,parent_id,description,is_active,publish_enabled,sort_order)
        VALUES (%s,%s,%s,%s,%s,%s,%s)
        RETURNING id,code,name,parent_id,description,is_active,publish_enabled,sort_order,created_at,updated_at""",
        (payload.code,payload.name.strip(),payload.parent_id,payload.description,payload.is_active,
         payload.publish_enabled,payload.sort_order)).fetchone()
    return dict(row)


@app.patch("/api/v1/categories/{category_id}", tags=["categories"])
def patch_master_category(category_id: int, payload: CategoryPatch,
                          user: dict = Depends(require_admin), conn=Depends(get_conn)):
    current=conn.execute("SELECT * FROM master_categories WHERE id=%s",(category_id,)).fetchone()
    if not current: raise ApiError("category_not_found","Категория не найдена",status=404)
    values=payload.dict(exclude_unset=True)
    if "name" in values and (values["name"] is None or not values["name"].strip()):
        raise ApiError("invalid_category_name", "Название категории не может быть пустым", status=422)
    if "parent_id" in values:
        if values["parent_id"] == category_id:
            raise ApiError("category_cycle","Категория не может быть родителем самой себе",status=422)
        if values["parent_id"] is not None and not conn.execute(
            "SELECT 1 FROM master_categories WHERE id=%s",(values["parent_id"],)).fetchone():
            raise ApiError("parent_category_not_found","Родительская категория не найдена",status=404)
        if values["parent_id"] is not None:
            cycle=conn.execute("""WITH RECURSIVE descendants(id) AS (
                SELECT id FROM master_categories WHERE parent_id=%s
                UNION ALL SELECT c.id FROM master_categories c JOIN descendants d ON c.parent_id=d.id
            ) SELECT 1 FROM descendants WHERE id=%s LIMIT 1""",(category_id,values["parent_id"])).fetchone()
            if cycle:
                raise ApiError("category_cycle","Нельзя назначить потомка родительской категорией",status=422)
    allowed={"name","parent_id","description","is_active","publish_enabled","sort_order"}
    sets=[]; params=[]
    for key,value in values.items():
        if key in allowed:
            sets.append(f"{key}=%s"); params.append(value.strip() if key=="name" and value is not None else value)
    if sets:
        sets.append("updated_at=now()")
        row=conn.execute(f"UPDATE master_categories SET {', '.join(sets)} WHERE id=%s RETURNING *",params+[category_id]).fetchone()
    else: row=current
    return dict(row)


@app.get("/api/v1/suppliers/{supplier_id}/category-mappings", tags=["categories"])
def list_supplier_category_mappings(supplier_id: int, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    if not conn.execute("SELECT 1 FROM suppliers WHERE id=%s",(supplier_id,)).fetchone():
        raise ApiError("supplier_not_found","Поставщик не найден",status=404)
    rows=conn.execute("""SELECT sc.external_id,sc.name,sc.parent_external_id,sc.path,
        scm.master_category_id,mc.name AS master_category_name,
        COALESCE(scm.is_active,FALSE) AS mapping_active,sc.updated_at
        FROM supplier_categories sc
        LEFT JOIN supplier_category_mappings scm ON scm.supplier_id=sc.supplier_id
          AND scm.supplier_category_external_id=sc.external_id
        LEFT JOIN master_categories mc ON mc.id=scm.master_category_id
        WHERE sc.supplier_id=%s ORDER BY sc.name,sc.external_id""",(supplier_id,)).fetchall()
    return [dict(row) for row in rows]


@app.put("/api/v1/suppliers/{supplier_id}/category-mappings", tags=["categories"])
def put_supplier_category_mappings(supplier_id: int, payload: SupplierCategoryMappingsPut,
                                  user: dict = Depends(require_admin), conn=Depends(get_conn)):
    if not conn.execute("SELECT 1 FROM suppliers WHERE id=%s",(supplier_id,)).fetchone():
        raise ApiError("supplier_not_found","Поставщик не найден",status=404)
    if len(payload.mappings)>5000:
        raise ApiError("too_many_mappings","За один запрос можно передать не более 5000 сопоставлений",status=422)
    ids=[m.supplier_category_external_id for m in payload.mappings]
    if len(ids)!=len(set(ids)):
        raise ApiError("duplicate_supplier_category","Категория поставщика указана несколько раз",status=422)
    external_ids=sorted(set(ids))
    master_ids=sorted({m.master_category_id for m in payload.mappings})
    if external_ids:
        found=conn.execute("SELECT external_id FROM supplier_categories WHERE supplier_id=%s AND external_id=ANY(%s)",
                           (supplier_id,external_ids)).fetchall()
        if len(found)!=len(external_ids):
            raise ApiError("supplier_category_not_found","Одна или несколько категорий поставщика не найдены",status=422)
    if master_ids:
        found=conn.execute("SELECT id FROM master_categories WHERE id=ANY(%s) AND is_active=TRUE",(master_ids,)).fetchall()
        if len(found)!=len(master_ids):
            raise ApiError("master_category_not_found","Одна или несколько master-категорий не найдены или отключены",status=422)
    conn.execute("DELETE FROM supplier_category_mappings WHERE supplier_id=%s",(supplier_id,))
    for mapping in payload.mappings:
        conn.execute("""INSERT INTO supplier_category_mappings
            (supplier_id,supplier_category_external_id,master_category_id,is_active,updated_at,updated_by)
            VALUES (%s,%s,%s,%s,now(),%s)""",
            (supplier_id,mapping.supplier_category_external_id,mapping.master_category_id,mapping.is_active,user["username"]))
    return {"supplier_id":supplier_id,"mappings_count":len(payload.mappings)}


@app.put("/api/v1/products/{master_id}/categories", tags=["categories"])
def assign_product_categories(master_id: int, payload: ProductCategoriesPut,
                              user: dict = Depends(require_admin), conn=Depends(get_conn)):
    if not conn.execute("SELECT 1 FROM master_products WHERE id=%s",(master_id,)).fetchone():
        raise ApiError("product_not_found","Товар не найден",status=404)
    if len(payload.category_ids)>100:
        raise ApiError("too_many_categories","Для одного товара можно назначить не более 100 категорий",status=422)
    ids=sorted(set(payload.category_ids))
    if ids:
        found=conn.execute("SELECT id FROM master_categories WHERE id=ANY(%s) AND is_active=TRUE",(ids,)).fetchall()
        if len(found)!=len(ids):
            raise ApiError("category_not_found","Одна или несколько категорий не найдены или отключены",status=422)
    conn.execute("DELETE FROM master_product_categories WHERE master_product_id=%s",(master_id,))
    for category_id in ids:
        conn.execute("INSERT INTO master_product_categories(master_product_id,category_id,assigned_by) VALUES (%s,%s,%s)",
                     (master_id,category_id,user["username"]))
    return {"master_product_id":master_id,"category_ids":ids}


@app.get("/api/v1/publisher/products/{master_id}/eligibility", tags=["publisher"])
def get_product_publication_eligibility(master_id: int, user: dict = Depends(require_operator), conn=Depends(get_conn)):
    import creatium_connector
    try:
        return creatium_connector.product_eligibility(conn, master_id)
    except KeyError:
        raise ApiError("product_not_found", "Товар не найден", status=404)


@app.get("/api/v1/publisher/settings", tags=["publisher"])
def get_publisher_settings(user: dict = Depends(require_operator), conn=Depends(get_conn)):
    row=conn.execute("SELECT enabled,currency,updated_at,updated_by FROM publisher_settings WHERE id=1").fetchone()
    return dict(row) if row else {"enabled":False,"currency":"RUB"}


@app.put("/api/v1/publisher/settings", tags=["publisher"])
def put_publisher_settings(payload: PublisherSettingsPut,
                           user: dict = Depends(require_admin), conn=Depends(get_conn)):
    if not re.fullmatch(r"[A-Za-z]{3}", payload.currency):
        raise ApiError("invalid_currency", "Код валюты должен состоять из трёх латинских букв", status=422)
    row=conn.execute("""UPDATE publisher_settings SET enabled=%s,currency=%s,updated_at=now(),updated_by=%s
        WHERE id=1 RETURNING enabled,currency,updated_at,updated_by""",
        (payload.enabled,payload.currency.upper(),user["username"])).fetchone()
    return dict(row)


@app.post("/creatium/connector/{dataset}", tags=["creatium"])
async def creatium_table_connector(dataset: str, request: Request):
    import json
    import creatium_connector as cc
    check_rate(connector_limit, source_key(request))
    if dataset not in cc.DATASETS:
        raise ApiError("unknown_dataset", "Неизвестный набор данных", status=422)
    token=request.headers.get("X-ITProvision-Token", "")
    expected=os.getenv("CREATIUM_CONNECTOR_TOKEN", "")
    if not expected or not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise ApiError("unauthorized", "Недействительный токен или HMAC-подпись", status=401)
    if connector_slots.locked():
        raise ApiError("rate_limited", "Слишком много запросов", status=429)
    async with connector_slots:
        raw=await bounded_body(request, max(1,security_int("CREATIUM_MAX_BODY_BYTES",1000000)))
        if not cc.validate_signature(raw, token, request.headers.get("X-ITProvision-Signature", "")):
            raise ApiError("unauthorized", "Недействительный токен или HMAC-подпись", status=401)
        try: payload=json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError,UnicodeDecodeError,RecursionError):
            raise ApiError("invalid_json", "Тело запроса должно содержать JSON", status=400) from None
        if not isinstance(payload,dict):
            raise ApiError("invalid_json", "Тело запроса должно содержать JSON-объект", status=400)
        return await run_in_threadpool(_connector_db_response, dataset, payload, len(raw))


def _connector_db_response(dataset, payload, request_bytes):
    import creatium_connector as cc
    from db import connect
    started=time.monotonic(); row_count=0; error_code=None
    with connect(repeatable_read=True) as conn:
        try:
            with conn.transaction():
                result=cc.build_response(conn,dataset,payload)
                response=JSONResponse(content=result)
                row_count=len(result["rows"])
        except OverflowError:
            error_code="result_too_large"
            response=JSONResponse(status_code=413,content=ApiError(error_code,"Превышен размер выдачи",status=413).to_dict())
        except (ValueError, KeyError):
            error_code="invalid_query"
            response=JSONResponse(status_code=400,content=ApiError(error_code,"Некорректные параметры запроса",status=400).to_dict())
        except Exception as exc:
            error_code="internal_error"
            LOG.error("Ошибка Creatium connector: %s",type(exc).__name__)
            response=JSONResponse(status_code=500,content=ApiError(error_code,"Внутренняя ошибка сервиса",status=500).to_dict())
        audit_sql = """INSERT INTO connector_requests(dataset,status_code,row_count,request_bytes,
            response_bytes,duration_ms,error_code) VALUES (%s,%s,%s,%s,%s,%s,%s)"""
        audit_args = (dataset,response.status_code,row_count,request_bytes,len(response.body),
                      round((time.monotonic()-started)*1000,3),error_code)
        if getattr(conn,"read_only",False) is True:
            # Отдельный технический канал журнала, у reader остаётся только чтение.
            with connect() as audit_conn:
                audit_conn.execute(audit_sql,audit_args)
        else:
            conn.execute(audit_sql,audit_args)
        return response


# --- мониторинг ----------------------------------------------------------

@app.get("/api/v1/monitoring", tags=["monitoring"])
def monitoring(user: dict = Depends(require_operator), conn=Depends(get_conn)):
    """Состояние Scheduler, Worker, очереди и счётчики каталога."""
    return api_service.monitoring_snapshot(conn)
