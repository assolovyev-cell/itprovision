"""Append-only tax treatment, independent of supplier feed observations."""
from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator

FINANCE_VERSION = "MVP-FINANCE-04.sql"
RateValue = Annotated[Decimal, Field(ge=0, lt=1, max_digits=7, decimal_places=6)]
MoneyValue = Annotated[Decimal, Field(ge=0, lt=10**14, max_digits=16, decimal_places=2)]


class CompanyTreatment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output_vat_rate: RateValue
    profit_tax_rate: Annotated[Decimal, Field(ge=0, le=1, max_digits=7, decimal_places=6)]
    direct_costs_ex_vat: MoneyValue = Decimal("0")


class SupplierTreatment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input_vat_rate: RateValue
    price_includes_vat: StrictBool
    input_vat_recoverable: StrictBool
    deduction_evidence: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def check_deduction(self):
        if self.input_vat_recoverable and (not self.input_vat_rate or not (self.deduction_evidence or "").strip()):
            raise ValueError("Для вычета необходимы предъявленный НДС и явное основание")
        return self


class ProfilePeriod(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(pattern=r"^[A-Za-z0-9._-]{1,40}$")
    valid_from: AwareDatetime
    valid_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_period(self):
        if self.valid_until is not None and self.valid_until <= self.valid_from:
            raise ValueError("Окончание действия должно следовать после начала")
        return self


class CompanyProfile(ProfilePeriod):
    treatment: CompanyTreatment


class SupplierProfile(ProfilePeriod):
    treatment: SupplierTreatment


def finance_schema_available(conn):
    relations = conn.execute("""SELECT to_regclass('public.finance_tax_profiles') IS NOT NULL
      AND to_regclass('public.schema_migrations') IS NOT NULL AS ready""").fetchone()
    if not relations or not relations["ready"]:
        return False
    return conn.execute("SELECT 1 FROM public.schema_migrations WHERE version=%s", (FINANCE_VERSION,)).fetchone() is not None


def get_profile_history(conn, scope):
    return conn.execute("""SELECT version,valid_from,valid_until,treatment,created_at,created_by
      FROM finance_tax_profiles WHERE scope_key=%s ORDER BY valid_from DESC""", (scope,)).fetchall()


def active_profile(conn, scope, at: datetime):
    row = conn.execute("""SELECT version,valid_from,valid_until,treatment FROM finance_tax_profiles
      WHERE scope_key=%s AND valid_from<=%s ORDER BY valid_from DESC LIMIT 1""", (scope, at)).fetchone()
    return row if row and (row["valid_until"] is None or at < row["valid_until"]) else None


def append_profile(conn, scope, profile, actor):
    from db import jsonb
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("ITProvision.tax." + scope,))
    latest = conn.execute("""SELECT valid_from FROM finance_tax_profiles
      WHERE scope_key=%s ORDER BY valid_from DESC LIMIT 1""", (scope,)).fetchone()
    duplicate = conn.execute("""SELECT 1 FROM finance_tax_profiles WHERE scope_key=%s AND version=%s""",
                             (scope, profile.version)).fetchone()
    if duplicate or latest and profile.valid_from <= latest["valid_from"]:
        raise ValueError("Версия уже существует или дата не позже последней версии")
    conn.execute("""INSERT INTO finance_tax_profiles(scope_key,version,valid_from,valid_until,treatment,created_by)
      VALUES (%s,%s,%s,%s,%s,%s)""", (scope, profile.version, profile.valid_from, profile.valid_until,
                                     jsonb(profile.treatment.model_dump(mode="json")), actor))
