"""Cron parsing helpers shared by schedule APIs and the scheduler worker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _field_values(expression: str, *, minimum: int, maximum: int) -> set[int]:
    values: set[int] = set()
    for raw_part in expression.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError("Cron fields cannot contain empty list items.")
        base, separator, raw_step = part.partition("/")
        step = int(raw_step) if separator else 1
        if step < 1:
            raise ValueError(f"Cron step '{raw_step}' must be greater than zero.")

        if base == "*":
            start, stop = minimum, maximum
        elif "-" in base:
            raw_start, raw_stop = base.split("-", 1)
            start, stop = int(raw_start), int(raw_stop)
        else:
            start = int(base)
            stop = maximum if separator else start

        if start < minimum or stop > maximum or start > stop:
            raise ValueError(
                f"Cron range '{base}' must be within [{minimum}, {maximum}] and ascending."
            )
        values.update(range(start, stop + 1, step))
    return values


def validate_cron(cron_expression: str) -> None:
    """Validate a five-field cron expression, including all list/range/step values."""
    fields = cron_expression.strip().split()
    if len(fields) != 5:
        raise ValueError("Expected a five-field cron expression (minute hour day month weekday).")
    limits = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6))
    for field, (minimum, maximum) in zip(fields, limits, strict=True):
        _field_values(field, minimum=minimum, maximum=maximum)


def cron_matches(
    cron_expression: str,
    dt: datetime,
    *,
    timezone_name: str = "UTC",
) -> bool:
    """Return whether a five-field cron expression matches an aware instant."""
    validate_cron(cron_expression)
    try:
        instant = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
        local_dt = instant.astimezone(ZoneInfo(timezone_name))
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone '{timezone_name}'.") from exc
    fields = cron_expression.strip().split()
    values = [
        _field_values(field, minimum=minimum, maximum=maximum)
        for field, (minimum, maximum) in zip(
            fields,
            ((0, 59), (0, 23), (1, 31), (1, 12), (0, 6)),
            strict=True,
        )
    ]
    cron_weekday = (local_dt.weekday() + 1) % 7
    day_of_month_matches = local_dt.day in values[2]
    day_of_week_matches = cron_weekday in values[4]
    day_of_month_is_wildcard = fields[2].startswith("*")
    day_of_week_is_wildcard = fields[4].startswith("*")
    if day_of_month_is_wildcard:
        day_matches = day_of_week_matches
    elif day_of_week_is_wildcard:
        day_matches = day_of_month_matches
    else:
        # Standard cron treats separately restricted day-of-month and weekday fields as OR.
        day_matches = day_of_month_matches or day_of_week_matches
    return (
        local_dt.minute in values[0]
        and local_dt.hour in values[1]
        and local_dt.month in values[3]
        and day_matches
    )


def next_cron_run(
    cron_expression: str,
    after: datetime,
    *,
    timezone_name: str = "UTC",
    horizon_days: int = 370,
) -> datetime | None:
    """Return the next matching UTC instant, searching at minute precision."""
    validate_cron(cron_expression)
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone '{timezone_name}'.") from exc
    cursor = after.replace(tzinfo=UTC) if after.tzinfo is None else after.astimezone(UTC)
    cursor = cursor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    end = cursor + timedelta(days=horizon_days)
    while cursor <= end:
        if cron_matches(cron_expression, cursor, timezone_name=timezone_name):
            return cursor
        cursor += timedelta(minutes=1)
    return None
