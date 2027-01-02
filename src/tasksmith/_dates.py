"""Owner of date and timestamp string forms, plus the shared calendar-date pattern (``YYYY-MM-DD``).

Every formatting and parsing of dates and timestamps goes through the functions
here. Errors from the standard library pass through unchanged. This module
imports only the standard library and reads no clock or settings.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone, tzinfo

__all__ = [
    "DATE_PATTERN",
    "DATE_RE",
    "format_date",
    "format_local_minute",
    "format_offset_seconds",
    "format_timestamp",
    "format_utc_compact",
    "format_utc_date",
    "format_utc_z",
    "parse_date",
    "parse_timestamp",
]

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
DATE_RE = re.compile(DATE_PATTERN)


def format_date(day: date) -> str:
    return day.isoformat()


def parse_date(text: str) -> date:
    return date.fromisoformat(text)


def format_utc_date(m: datetime) -> str:
    return m.astimezone(timezone.utc).strftime("%Y-%m-%d")


def format_utc_z(m: datetime) -> str:
    return m.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_utc_compact(m: datetime) -> str:
    return m.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def format_local_minute(m: datetime, tz: tzinfo) -> str:
    return m.astimezone(tz).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")


def format_offset_seconds(m: datetime, tz: tzinfo) -> str:
    return m.astimezone(tz).isoformat(timespec="seconds")


def format_timestamp(m: datetime) -> str:
    return m.isoformat()


def parse_timestamp(text: str, naive_tz: tzinfo | None = None) -> datetime:
    dt = datetime.fromisoformat(text)
    if naive_tz is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=naive_tz)
    return dt
