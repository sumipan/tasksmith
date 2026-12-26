"""Shared calendar-date pattern (``YYYY-MM-DD``)."""

from __future__ import annotations

import re

__all__ = ["DATE_PATTERN", "DATE_RE"]

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
DATE_RE = re.compile(DATE_PATTERN)
