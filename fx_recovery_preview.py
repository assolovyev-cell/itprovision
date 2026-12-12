"""D2. Диагностика синтетического снимка без ввода-вывода и допуска цены."""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json

from fx_controls import (
    FAMILIES, MarketObservation, RecoveryFence, ResolvedVector, convert_to_rub,
    emergency_reasons, expired_evidence, fresh, recovery_conflicts, recovery_stability,
)


def _json(value):
    return json.dumps(value, default=str, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":"))


@dataclass(frozen=True)
class PricingSnapshot:
    master_product_id: int
    supplier_id: int
    offer_id: int
    amount_rub: Decimal
    retail: Decimal
    minimum_margin: Decimal
    margin: Decimal
    rule_json: str
    report_json: str

    @classmethod
    def capture(cls, master_product_id, decision):
        """Снять неизменяемую копию результата financial_decision для расчёта в RUB."""
        if decision is None:
            return None
        candidate = decision["candidate"]
        report = decision["financial_report"]
        rule = decision["rule"]
        if (candidate.currency != "RUB" or report["blocks"]
                or report["offer_id"] != candidate.offer_id
                or not report["profitability"]["tax_data_complete"]
                or decision["retail"] < Decimal(report["minimum_sale_price"])):
            raise ValueError("invalid_pricing_decision")
        return cls(master_product_id, candidate.supplier_id, candidate.offer_id,
                   candidate.procurement_price, decision["retail"],
                   Decimal(rule["min_margin_percent"]),
                   Decimal(report["profitability"]["commercial_margin_percent"]),
                   _json(rule), _json(report))


@dataclass(frozen=True)
class RecoveryInput:
    master_product_id: int
    sale_currency: str
    supplier_id: int
    offer_id: int
    source_currency: str
    risk_state: str
    incident_epoch: int
    generation: int
    activation_revision: int
    previous_price: Decimal
    previous_margin: Decimal
    anchor: Decimal
    raw_amount: Decimal | None
    raw_rate: Decimal | None
    pricing: PricingSnapshot | None
    vector: ResolvedVector | None
    versions: tuple[tuple[str, str], ...]
    timestamps: tuple[tuple[str, datetime], ...]
    deadlines: tuple[tuple[str, timedelta], ...]
    observations: tuple[MarketObservation, ...]
    accepted_sources: tuple[str, ...]
    max_gap: timedelta | None


@dataclass(frozen=True)
class Preview:
    snapshot: RecoveryInput
    evaluated_at: datetime
    price: Decimal | None
    amount_rub: Decimal | None
    rate: Decimal | None
    stability: str
    reasons: tuple[str, ...]
    status: str
    fence: RecoveryFence
    incident_reasons: tuple[str, ...] = ()

    def same_dependencies(self, current):
        """Диагностическое сравнение входов, не проверка разрешения."""
        return self.fence.dependencies_digest == current.fence.dependencies_digest

    def conflicts(self, current, *, staged_until, now):
        """Сравнение без административного подтверждения и живого доказательства."""
        return recovery_conflicts(self.fence, current.fence, staged_until=staged_until,
                                  now=now, admin_authorized=False, live_proof=False)


def _matches_vector(item):
    """Проверить привязку готового вектора без повторного разрешения политик."""
    vector = item.vector
    if not vector or not vector.diagnostic_digest:
        return False
    scopes = ((None, None), (None, item.source_currency), (item.supplier_id, None),
              (item.supplier_id, item.source_currency))
    expected = tuple((scope, family) for family in FAMILIES for scope in scopes)
    if tuple((scope, family) for scope, family, _ in vector.members) != expected:
        return False
    if tuple(family for family, _ in vector.values) != tuple(FAMILIES):
        return False
    if tuple(family for family, _ in vector.origins) != tuple(FAMILIES):
        return False
    revisions = {(scope, family): revision for scope, family, revision in vector.members}
    for family, fields in FAMILIES.items():
        values = dict(dict(vector.values)[family])
        origins = dict(dict(vector.origins)[family])
        if set(values) != set(fields) or set(origins) != set(fields):
            return False
        for scope, revision in origins.values():
            if revision is None or revisions.get((scope, family)) != revision:
                return False
    # Формат digest совпадает с resolve_vector; это только диагностика.
    payload = (item.supplier_id, item.source_currency, vector.members, vector.values, vector.origins)
    expected_digest = sha256(json.dumps(payload, default=str, separators=(",", ":"),
                                         allow_nan=False).encode()).hexdigest()
    return expected_digest == vector.diagnostic_digest


def _canonical(value):
    """Нормализация представления без округления исходных Decimal."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            return {"decimal": str(value)}
        sign, digits, exponent = value.as_tuple()
        digits = list(digits)
        if not any(digits):
            return {"decimal": [0, [0], 0]}
        while len(digits) > 1 and digits[-1] == 0:
            digits.pop()
            exponent += 1
        return {"decimal": [sign, digits, exponent]}
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat() if value.utcoffset() is not None else value.isoformat()
    if isinstance(value, timedelta):
        return [value.days, value.seconds, value.microseconds]
    if isinstance(value, dict):
        return {key: _canonical(v) for key, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_canonical(v) for v in value]
    return value


def dependency_digest(item):
    data = asdict(item)
    # Исходные текстовые представления суммы/курса сохраняются в идентичности
    # доказательства; числовые ячейки и расчётные значения не округляются.
    for name in ("raw_amount", "raw_rate"):
        if data[name] is not None:
            data[name] = str(data[name])
    for name in ("versions", "timestamps", "deadlines", "observations", "accepted_sources"):
        data[name] = sorted((_canonical(value) for value in data[name]), key=_json)
    return sha256(_json(_canonical(data)).encode()).hexdigest()


def _input_reasons(item):
    reasons = []
    for name in ("incident_epoch", "generation", "activation_revision"):
        value = getattr(item, name)
        if type(value) is not int or value < 0:
            reasons.append("invalid:" + name)
    for name in ("previous_price", "previous_margin", "anchor", "raw_amount", "raw_rate"):
        value = getattr(item, name)
        if value is None and name in ("previous_price", "raw_amount", "raw_rate"):
            continue
        if not isinstance(value, Decimal) or not value.is_finite():
            reasons.append("invalid:" + name)
    if item.pricing is not None:
        for name in ("amount_rub", "retail", "minimum_margin", "margin"):
            value = getattr(item.pricing, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                reasons.append("invalid_pricing:" + name)
    for name, value in item.timestamps:
        if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
            reasons.append("invalid_timestamp:" + name)
    for point in item.observations:
        if (not isinstance(point.observed_at, datetime) or point.observed_at.utcoffset() is None
                or not isinstance(point.rate, Decimal) or not point.rate.is_finite()):
            reasons.append("invalid_market_inputs")
    return tuple(dict.fromkeys(reasons))


def preview(item: RecoveryInput, *, now: datetime) -> Preview:
    if now.utcoffset() is None:
        raise ValueError("timezone_required")
    reasons = list(_input_reasons(item))
    if reasons:
        dependencies = dependency_digest(item)
        digest = sha256(_json(("D2-v2-invalid", asdict(item), now, reasons)).encode()).hexdigest()
        fence = RecoveryFence((item.master_product_id, item.sale_currency), item.incident_epoch,
                              item.generation, "", item.activation_revision, digest, dependencies)
        return Preview(item, now, None, None, None, "not_evaluated", tuple(reasons),
                       "NO_CALCULATION", fence)
    incident_reasons = ()
    deadlines = dict(item.deadlines)
    stamps = dict(item.timestamps)
    versions = dict(item.versions)
    if (len(stamps) != len(item.timestamps) or len(deadlines) != len(item.deadlines)
            or len(versions) != len(item.versions)):
        reasons.append("duplicate_dependency")
    if not versions or any(not k or not v for k, v in item.versions):
        reasons.append("missing_versions")
    if any(type(key) is not int or key <= 0 for key in
           (item.master_product_id, item.supplier_id, item.offer_id)):
        reasons.append("invalid_target")
    if item.risk_state not in ("NORMAL", "BLOCKED", "RECOVERY"):
        reasons.append("invalid_risk_state" if item.risk_state else "missing_state")
    elif item.risk_state == "NORMAL":
        reasons.append("not_recovery_context")
    # Минимум диагностического fixture из D2. Полный состав рабочего
    # доказательства остаётся предметом отдельной интеграции.
    for name in ("receipt", "stock", "rule"):
        if not versions.get(name):
            reasons.append("missing_fixture_version:" + name)

    # Только сценарий с явной зависимостью от расчётного и рыночного курса.
    applicable = (item.sale_currency == "RUB" and item.source_currency != "RUB"
                  and len(item.source_currency) == 3 and item.source_currency.isascii()
                  and item.source_currency.isalpha() and item.source_currency.isupper())
    if not applicable:
        reasons.append("unsupported_exposure")
    market_stamp = max((p.observed_at for p in item.observations
                        if p.source in item.accepted_sources and p.observed_at.utcoffset() is not None
                        and p.observed_at <= now), default=None)
    if market_stamp != stamps.get("market"):
        reasons.append("market_timestamp_mismatch")
    for name in ("price", "settlement", "stock", "offer", "market"):
        if stamps.get(name) is None:
            reasons.append("missing:" + name)
        if deadlines.get(name) is None:
            reasons.append("missing_deadline:" + name)
    try:
        for name in expired_evidence(timestamps=stamps, deadlines=deadlines, now=now):
            if stamps.get(name) is not None:
                reasons.append("stale_or_future:" + name)
    except ValueError as exc:
        reasons.append(str(exc))
        # Неполная политика не должна скрывать истечение остальных сроков.
        for name, ttl in deadlines.items():
            stamp = stamps.get(name)
            if (stamp is not None and isinstance(ttl, timedelta) and ttl > timedelta(0)
                    and not fresh(stamp, now, ttl)):
                reasons.append("stale_or_future:" + name)
    try:
        stability = recovery_stability(item.observations, now=now,
                                       accepted_sources=item.accepted_sources, max_gap=item.max_gap)
    except (ValueError, ArithmeticError):
        stability = "invalid_market_inputs"
    if stability != "stability_confirmed":
        reasons.append(stability)

    amount = rate = price = None
    result = item.pricing
    if item.raw_amount is None:
        reasons.append("missing_amount")
    if item.raw_rate is None:
        reasons.append("missing_rate")
    if result is None:
        reasons.append("missing_pricing")
    if applicable and item.raw_amount is not None and item.raw_rate is not None:
        try:
            amount, rate = convert_to_rub(item.raw_amount, item.raw_rate)
        except (ValueError, ArithmeticError):
            reasons.append("invalid_conversion")
        if result and amount is not None:
            if ((item.master_product_id, item.supplier_id, item.offer_id, amount)
                    != (result.master_product_id, result.supplier_id, result.offer_id, result.amount_rub)
                    or amount <= 0 or not result.retail.is_finite() or result.retail <= 0):
                reasons.append("pricing_mismatch")
            else:
                price = result.retail

    vector = item.vector
    vector_id = vector.diagnostic_digest if vector else ""
    if not _matches_vector(item):
        reasons.append("missing_or_mismatched_vector")
    elif price is not None:
        try:
            policy = dict(dict(vector.values)["risk"])
            if deadlines.get("settlement") != timedelta(seconds=policy["settlement_ttl_seconds"]):
                reasons.append("settlement_policy_mismatch")
            incident_reasons = emergency_reasons(
                current=rate, anchor=item.anchor, old_margin=item.previous_margin,
                new_margin=result.margin, minimum_margin=result.minimum_margin, risk_policy=policy)
            reasons.extend(incident_reasons)
            if any(reason != "minimum_margin" for reason in incident_reasons):
                # Стабильность на новом уровне сама по себе не подтверждает
                # критерий восстановления относительно прежнего anchor.
                reasons.append("recovery_criteria_unconfirmed")
        except (ValueError, ArithmeticError, KeyError, TypeError):
            reasons.append("invalid_risk_inputs")

    status = "NO_CALCULATION" if price is None else "INCOMPLETE" if reasons else "PREVIEW_READY"
    dependencies = dependency_digest(item)
    digest = sha256(_json(("D2-v2", asdict(item), now, price, amount, rate,
                           stability, reasons, status)).encode()).hexdigest()
    fence = RecoveryFence((item.master_product_id, item.sale_currency), item.incident_epoch,
                          item.generation, vector_id, item.activation_revision, digest, dependencies)
    return Preview(item, now, price, amount, rate, stability, tuple(reasons), status, fence, incident_reasons)
