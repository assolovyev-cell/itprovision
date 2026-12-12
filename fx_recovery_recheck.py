"""Диагностическая повторная оценка выбранных целей (подготовительная часть D4).

Только явно переданные снимки; без административного подтверждения, записи и CAS.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from fx_recovery_batch_review import BatchReview, ReviewRow, Target, build_review
from fx_recovery_preview import RecoveryInput


@dataclass(frozen=True)
class RecheckRow:
    target: Target
    status: str
    reasons: tuple[str, ...]
    changed_dependencies: tuple[str, ...]
    original: ReviewRow | None
    current: ReviewRow | None


@dataclass(frozen=True)
class RecheckReport:
    evaluated_at: datetime
    original_evaluated_at: datetime
    review_until: datetime | None
    rows: tuple[RecheckRow, ...]
    counts: tuple[tuple[str, int], ...]
    reason_counts: tuple[tuple[str, int], ...]
    unrequested_targets: tuple[Target, ...]
    invalid_current_rows: int
    requested_count: int


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _validate_target(target):
    if (not isinstance(target, tuple) or len(target) != 2 or type(target[0]) is not int
            or target[0] <= 0 or not isinstance(target[1], str)
            or len(target[1]) != 3 or not target[1].isascii()
            or not target[1].isalpha() or not target[1].isupper()):
        raise ValueError("invalid_selected_target")
    return target


def _time_reasons(previous, now, review_until):
    reasons = []
    if not _aware(previous.evaluated_at):
        reasons.append("invalid_original_evaluation_time")
    elif now < previous.evaluated_at:
        reasons.append("evaluation_time_before_original")
    if review_until is None:
        reasons.append("review_deadline_unconfirmed")
    elif (not _aware(review_until) or
          (_aware(previous.evaluated_at) and review_until <= previous.evaluated_at)):
        reasons.append("invalid_review_deadline")
    elif now >= review_until:
        reasons.append("review_expired")
    return tuple(reasons)


def _changes(original, current):
    """Сравнение входов без сравнения времени вычисления preview_digest."""
    old, new = original.preview, current.preview
    if old is None or new is None:
        return ()
    changes = []
    for field in ("incident_epoch", "generation", "vector_id", "activation_revision",
                  "dependencies_digest"):
        if getattr(old.fence, field) != getattr(new.fence, field):
            changes.append(field)
    for field in ("supplier_id", "offer_id", "source_currency", "risk_state",
                  "raw_amount", "raw_rate", "pricing", "previous_price", "previous_margin", "anchor"):
        if getattr(old.snapshot, field) != getattr(new.snapshot, field):
            changes.append(field)
    for field in ("versions", "timestamps", "deadlines"):
        a, b = dict(getattr(old.snapshot, field)), dict(getattr(new.snapshot, field))
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b or a[key] != b[key]:
                changes.append(f"{field}:{key}")
    if original.candidate_price != current.candidate_price:
        changes.append("candidate_price")
    if original.status != current.status:
        changes.append("diagnostic_status")
    return tuple(changes)


def _compare(target, original, current, temporal):
    reasons = list(temporal)
    changes = ()
    if original is None:
        reasons.append("missing_original_target")
    elif original.status != "PREVIEW_READY":
        reasons.append("original_preview_not_ready")
    if current is None:
        reasons.append("missing_current_target")
    elif current.status != "PREVIEW_READY":
        reasons.append("current_preview_not_ready")
        reasons.extend("current:" + reason for reason in current.reasons)
    if original is not None and current is not None:
        changes = _changes(original, current)
        if changes:
            reasons.append("diagnostic_result_changed")
    if original is None:
        status = "MISSING_ORIGINAL"
    elif current is None:
        status = "MISSING_CURRENT"
    elif original.preview is None or current.preview is None:
        status = "UNAVAILABLE_DIAGNOSTIC"
    elif changes:
        status = "CHANGED_DIAGNOSTIC"
    elif "review_expired" in temporal:
        status = "EXPIRED_DIAGNOSTIC"
    elif reasons:
        status = "INCOMPLETE_DIAGNOSTIC"
    else:
        status = "UNCHANGED_DIAGNOSTIC"
    return RecheckRow(target, status, tuple(dict.fromkeys(reasons)), changes, original, current)


def recheck_review(previous: BatchReview, current_inputs: Iterable[RecoveryInput], *,
                   targets: Iterable[Target], now: datetime,
                   review_until: datetime | None) -> RecheckReport:
    """Сопоставить только явно выбранные цели; новое вычисление не даёт разрешения.

    Срок рассмотрения передаётся явно. Отсутствие срока — диагностический пробел,
    а не основание назначить общий TTL. Новые цели не добавляются к выбору.
    """
    if not isinstance(previous, BatchReview):
        raise ValueError("invalid_original_review")
    if not _aware(now):
        raise ValueError("timezone_required")
    requested = tuple(_validate_target(target) for target in targets)
    selected = frozenset(requested)
    latest = build_review(current_inputs, now=now)
    original_rows = {row.target: row for row in previous.rows if row.target is not None}
    current_rows = {row.target: row for row in latest.rows if row.target is not None}
    temporal = _time_reasons(previous, now, review_until)
    rows = tuple(_compare(target, original_rows.get(target), current_rows.get(target), temporal)
                 for target in sorted(selected))
    counts = Counter(row.status for row in rows)
    reasons = Counter(reason for row in rows for reason in row.reasons)
    return RecheckReport(
        now, previous.evaluated_at, review_until, rows, tuple(sorted(counts.items())),
        tuple(sorted(reasons.items())), tuple(sorted(current_rows.keys() - selected)),
        sum(row.target is None for row in latest.rows), len(requested),
    )
