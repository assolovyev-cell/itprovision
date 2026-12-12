"""D3: групповой диагностический предпросмотр, без записи и допуска цен."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

from fx_recovery_preview import Preview, RecoveryInput, preview

Target = tuple[int, str]


@dataclass(frozen=True)
class ReviewRow:
    target: Target | None
    status: str
    reasons: tuple[str, ...]
    previous_price: Decimal | None = None
    candidate_price: Decimal | None = None
    difference: Decimal | None = None
    difference_percent: Decimal | None = None
    preview: Preview | None = None
    occurrences: int = 1
    snapshot_digests: tuple[str, ...] = ()


@dataclass(frozen=True)
class BatchReview:
    evaluated_at: datetime
    rows: tuple[ReviewRow, ...]
    counts: tuple[tuple[str, int], ...]
    reason_counts: tuple[tuple[str, int], ...]
    requested_count: int

    def select(self, targets):
        """Выбор для рассмотрения, не подтверждение и не изменение состояния."""
        selected = frozenset(targets)
        known = {row.target for row in self.rows if row.target is not None}
        return ReviewSelection(
            tuple(row for row in self.rows if row.target in selected),
            tuple(sorted(selected - known)),
        )


@dataclass(frozen=True)
class ReviewSelection:
    rows: tuple[ReviewRow, ...]
    unknown_targets: tuple[Target, ...]


def _target(item):
    if (not isinstance(item, RecoveryInput) or type(item.master_product_id) is not int
            or item.master_product_id <= 0 or not isinstance(item.sale_currency, str)
            or len(item.sale_currency) != 3 or not item.sale_currency.isascii()
            or not item.sale_currency.isalpha() or not item.sale_currency.isupper()):
        return None
    return item.master_product_id, item.sale_currency


def _row(target, result, occurrences):
    prior = result.snapshot.previous_price
    candidate = result.price
    difference = percent = None
    if (isinstance(prior, Decimal) and prior.is_finite() and prior >= 0
            and candidate is not None and candidate.is_finite()):
        with localcontext() as ctx:
            ctx.prec = 100
            difference = candidate - prior
            if prior > 0:
                percent = (difference * 100 / prior).quantize(Decimal("0.01"),
                                                               rounding=ROUND_HALF_EVEN)
    return ReviewRow(target, result.status, result.reasons, prior, candidate, difference,
                     percent, result, occurrences, (result.fence.preview_digest,))


def build_review(items, *, now):
    """Один диагностический результат на цель, отдельные ошибки без цели.

    Конфликтующие снимки не объединяются в расчёт; выбор не разрешает публикацию.
    Никакого суммирования цен разных товаров.
    """
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone_required")
    groups = defaultdict(list)
    invalid = []
    requested_count = 0
    for item in items:
        requested_count += 1
        target = _target(item)
        if target is None:
            invalid.append(ReviewRow(None, "INVALID_INPUT", ("invalid_target",)))
            continue
        try:
            result = preview(item, now=now)
        except (ValueError, TypeError, ArithmeticError, AttributeError, KeyError):
            # Ошибка формата конкретного входа не отменяет остальные цели.
            groups[target].append(None)
        else:
            groups[target].append(result)
    rows = []
    for target, results in sorted(groups.items()):
        valid = [result for result in results if result is not None]
        digests = tuple(sorted({result.fence.preview_digest for result in valid}))
        if len(results) > 1 and (len(valid) != len(results) or len(digests) != 1):
            rows.append(ReviewRow(target, "DUPLICATE_CONFLICT", ("conflicting_target_snapshots",),
                                  occurrences=len(results), snapshot_digests=digests))
        elif not valid:
            rows.append(ReviewRow(target, "INVALID_INPUT", ("invalid_snapshot",)))
        else:
            try:
                rows.append(_row(target, valid[0], len(results)))
            except (ArithmeticError, TypeError, ValueError):
                rows.append(ReviewRow(target, "INVALID_INPUT", ("invalid_price_comparison",),
                                      occurrences=len(results), snapshot_digests=digests))
    rows.extend(invalid)
    counts = Counter(row.status for row in rows)
    reasons = Counter(reason for row in rows for reason in set(row.reasons))
    return BatchReview(now, tuple(rows), tuple(sorted(counts.items())),
                       tuple(sorted(reasons.items())), requested_count)
