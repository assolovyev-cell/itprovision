"""FX calculations and proof checks. Readiness is distinct from release authority."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
from fractions import Fraction
from hashlib import sha256
import json
import re
from statistics import median

D = Decimal
FAMILIES = {
    "risk": ("rise_percent", "drop_pp", "drop_relative", "settlement_ttl_seconds"),
    "recalculation": ("auto_enabled", "mode", "rise_trigger_percent", "fall_trigger_percent",
                      "delay_seconds", "interval_seconds", "batch_size", "max_attempts", "max_wait_seconds"),
    "notification": ("fall_notify_percent",),
    "poll.CBR": ("interval_seconds",),
    "poll.MARKET": ("interval_seconds",),
    "poll.SUPPLIER": ("interval_seconds",),
}
MARKET_TTL = timedelta(minutes=15)
RECOVERY_WINDOW = timedelta(hours=1)
MAX_SETTLEMENT_TTL = timedelta(hours=72)


def exchange_decimal(value, *, positive=True):
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,14}(?:[.,][0-9]{1,60})?", value):
        number = D(value.replace(",", "."))
    else:
        raise ValueError("invalid_fx_decimal")
    if (not number.is_finite() or number < 0 or positive and number == 0
            or len(number.as_tuple().digits) > 74 or abs(number.as_tuple().exponent) > 60
            or number >= 10**14):
        raise ValueError("invalid_fx_decimal")
    return number


def calculation_rate(raw):
    result = exchange_decimal(raw).quantize(D("0.0001"), rounding=ROUND_HALF_EVEN)
    if result <= 0:
        raise ValueError("zero_rounded_fx_rate")
    return result


def convert_to_rub(source_amount, original_rate):
    """DB01-R01: only one rounding of the RUB amount after conversion."""
    rate = calculation_rate(original_rate)
    with localcontext() as ctx:
        ctx.prec = 100
        return (exchange_decimal(source_amount) * rate).quantize(D("0.01"), rounding=ROUND_HALF_EVEN), rate


@dataclass(frozen=True)
class PolicyVersion:
    supplier_id: int | None
    currency: str | None
    family: str
    revision: int
    values: dict


@dataclass(frozen=True)
class ResolvedVector:
    members: tuple
    values: tuple
    origins: tuple
    diagnostic_digest: str


def _positive_id(value):
    return type(value) is int and value > 0


def _policy_value(key, value):
    if key == "auto_enabled":
        if type(value) is bool:
            return value
    elif key == "mode":
        if value in ("ANY_CHANGE", "THRESHOLD", "SCHEDULE", "COMBINED", "MANUAL"):
            return value
    elif key.endswith("_seconds") or key in ("batch_size", "max_attempts"):
        if type(value) is int and value >= (0 if key == "delay_seconds" else 1):
            limits = {"settlement_ttl_seconds": int(MAX_SETTLEMENT_TTL.total_seconds()), "max_attempts": 10}
            if key not in limits or value <= limits[key]:
                return value
    else:
        number = exchange_decimal(D(value) if type(value) is int else value)
        if key not in {"drop_pp", "drop_relative", "fall_notify_percent", "fall_trigger_percent"} or number <= 100:
            return number
    raise ValueError("invalid_policy_field")


def resolve_vector(supplier_id, currency, versions):
    """Resolve 4 scopes × 6 slots. This digest is diagnostic, not a seal or DB contract."""
    if not _positive_id(supplier_id) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("invalid_policy_pair")
    scopes = ((None, None), (None, currency), (supplier_id, None), (supplier_id, currency))
    by_slot = {}
    for version in versions:
        slot = (version.supplier_id, version.currency)
        key = (slot, version.family)
        if (slot not in scopes or version.family not in FAMILIES or key in by_slot
                or not _positive_id(version.revision)
                or version.supplier_id is not None and not _positive_id(version.supplier_id)):
            raise ValueError("invalid_or_duplicate_policy_slot")
        if not version.values.keys() <= set(FAMILIES[version.family]):
            raise ValueError("unsupported_policy_field")
        by_slot[key] = version
    members, values, origins = [], [], []
    for family, keys in FAMILIES.items():
        current, current_origins = {}, {}
        for rank, scope in enumerate(scopes):
            version = by_slot.get((scope, family))
            members.append((scope, family, version.revision if version else None))
            if version:
                for key in keys:
                    raw = version.values.get(key)
                    if raw is not None:
                        current[key] = _policy_value(key, raw)
                        current_origins[key] = (scope, version.revision)
            if rank == 0 and current.keys() != set(keys):
                raise ValueError("incomplete_global_policy")
        values.append((family, tuple(sorted(current.items()))))
        origins.append((family, tuple(sorted(current_origins.items()))))
    payload = (supplier_id, currency, members, values, origins)
    digest = sha256(json.dumps(payload, default=str, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return ResolvedVector(tuple(members), tuple(values), tuple(origins), digest)


@dataclass(frozen=True)
class MarketObservation:
    identity: str
    source: str
    observed_at: datetime
    rate: Decimal


def fresh(observed, now, ttl):
    return observed is not None and observed.utcoffset() is not None and now.utcoffset() is not None and (
        timedelta(0) <= now - observed < ttl)


def recovery_stability(observations, *, now, accepted_sources, max_gap=None):
    """Check the approved temporal spread; a missing coverage policy cannot pass."""
    if max_gap is None:
        return "coverage_policy_unconfirmed"
    if not timedelta(0) < max_gap <= MARKET_TTL:
        raise ValueError("invalid_monitoring_gap")
    points = {}
    readings = set()
    for item in observations:
        if item.source in accepted_sources and fresh(item.observed_at, now, RECOVERY_WINDOW):
            if not item.identity or item.identity in readings or item.observed_at in points:
                return "duplicate_or_incomparable_market_observations"
            readings.add(item.identity)
            points[item.observed_at] = exchange_decimal(item.rate)
    stamps = sorted(points)
    if len(stamps) < 3 or not fresh(stamps[-1], now, MARKET_TTL):
        return "insufficient_market_observations"
    intervals = [now - RECOVERY_WINDOW, *stamps, now]
    if any(right - left > max_gap for left, right in zip(intervals, intervals[1:])):
        return "market_coverage_gap"
    rates = [Fraction(rate) for rate in points.values()]
    spread = (max(rates) - min(rates)) / median(rates) * 100
    return "stability_confirmed" if spread <= Fraction(1, 2) else "unstable_market"


def emergency_reasons(*, current, anchor, old_margin, new_margin, minimum_margin, risk_policy):
    """Independent checks. Returning no reason is not authority to clear an incident."""
    current, anchor = Fraction(exchange_decimal(current)), Fraction(exchange_decimal(anchor))
    old_margin, new_margin, minimum_margin = map(Fraction, (old_margin, new_margin, minimum_margin))
    drop = old_margin - new_margin
    return tuple(reason for reason, breached in (
        ("rate_rise", (current - anchor) * 100 / anchor > Fraction(risk_policy["rise_percent"])),
        ("margin_drop_pp", drop >= Fraction(risk_policy["drop_pp"])),
        ("margin_drop_relative", old_margin > 0 and drop * 100 / old_margin >= Fraction(risk_policy["drop_relative"])),
        ("minimum_margin", new_margin < minimum_margin),
    ) if breached)


def expired_evidence(*, timestamps, deadlines, now):
    """Report each missing or expired dependency independently of import schedules."""
    names = ("price", "settlement", "stock", "offer", "market")
    for name in names:
        if not isinstance(deadlines.get(name), timedelta) or deadlines[name] <= timedelta(0):
            raise ValueError("unconfirmed_evidence_deadline")
    if deadlines["settlement"] > MAX_SETTLEMENT_TTL or deadlines["market"] > MARKET_TTL:
        raise ValueError("evidence_deadline_exceeds_guard")
    return tuple(name for name in names if not fresh(timestamps.get(name), now, deadlines[name]))


@dataclass(frozen=True)
class RecoveryFence:
    """One read-only D4 comparison token; the eventual writer must lock dependencies."""
    target: tuple[int, str]
    incident_epoch: int
    generation: int
    vector_id: str
    activation_revision: int
    preview_digest: str
    dependencies_digest: str


def recovery_conflicts(staged, current, *, staged_until, now, admin_authorized, live_proof):
    """Diagnose stale confirmations. No state transition or release on success."""
    conflicts = []
    if admin_authorized is not True:
        conflicts.append("admin_approval_required")
    if staged_until.utcoffset() is None or now.utcoffset() is None or now >= staged_until:
        conflicts.append("preview_expired")
    if staged != current:
        conflicts.append("recovery_fence_changed")
    if live_proof is not True:
        conflicts.append("live_proof_missing")
    return tuple(conflicts)
