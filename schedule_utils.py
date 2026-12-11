"""Schedule calculation helpers for ITProvision 0.6.3."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def validate_cron(expression: str, timezone_name: str = "UTC") -> None:
    if not expression or len(expression.strip()) > 120:
        raise ValueError("Для CRON требуется выражение длиной до 120 символов")
    try:
        CronTrigger.from_crontab(expression.strip(), timezone=ZoneInfo(timezone_name))
    except Exception as exc:
        raise ValueError(f"Некорректное CRON-выражение: {exc}") from exc


def compute_next_run(schedule_mode: str, *, interval_minutes: int | None = None,
                     cron_expression: str | None = None, timezone_name: str = "UTC",
                     now: datetime | None = None) -> datetime | None:
    """Return the first scheduled instant strictly after now, stored as UTC."""
    mode = str(schedule_mode).upper()
    if mode == "MANUAL":
        return None
    now_utc = _aware(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    tz = ZoneInfo(timezone_name)
    local_now = now_utc.astimezone(tz)
    if mode == "INTERVAL":
        if interval_minutes is None or not 5 <= int(interval_minutes) <= 10080:
            raise ValueError("interval_minutes должен быть от 5 до 10080")
        trigger = IntervalTrigger(minutes=int(interval_minutes),
                                  start_date=local_now + timedelta(minutes=int(interval_minutes)),
                                  timezone=tz)
    elif mode == "CRON":
        validate_cron(str(cron_expression or ""), timezone_name)
        trigger = CronTrigger.from_crontab(str(cron_expression).strip(), timezone=tz)
    else:
        raise ValueError("schedule_mode должен быть MANUAL, INTERVAL или CRON")
    result = trigger.get_next_fire_time(None, local_now)
    return result.astimezone(timezone.utc) if result else None


def next_after(schedule_mode: str, due_at: datetime, now: datetime, *,
               interval_minutes: int | None = None, cron_expression: str | None = None,
               timezone_name: str = "UTC") -> datetime | None:
    """Advance a schedule beyond now, skipping all missed slots.

    INTERVAL is advanced in elapsed UTC minutes. CRON is evaluated in its
    configured IANA timezone and returns the first cron occurrence after now.
    """
    mode = str(schedule_mode).upper()
    due_utc = _aware(due_at).astimezone(timezone.utc)
    now_utc = _aware(now).astimezone(timezone.utc)

    if mode == "INTERVAL":
        if interval_minutes is None or not 5 <= int(interval_minutes) <= 10080:
            raise ValueError("interval_minutes должен быть от 5 до 10080")
        step = timedelta(minutes=int(interval_minutes))
        elapsed = now_utc - due_utc
        # Always advance at least one slot; if several slots were missed,
        # jump directly to the first slot strictly later than now.
        missed_slots = max(1, int(elapsed // step) + 1)
        return due_utc + step * missed_slots

    if mode == "CRON":
        tz = ZoneInfo(timezone_name)
        validate_cron(str(cron_expression or ""), timezone_name)
        trigger = CronTrigger.from_crontab(str(cron_expression).strip(), timezone=tz)
        now_local = now_utc.astimezone(tz)
        result = trigger.get_next_fire_time(now_local, now_local)
        return result.astimezone(timezone.utc) if result else None

    return None
