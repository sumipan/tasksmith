"""Runtime settings the tasksmith core receives from the host (value injection)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tasksmith.errors import InvalidValueError, TasksmithError
from tasksmith.runtime import NotConfiguredError

if TYPE_CHECKING:
    from tasksmith.execution import ExecutorKind
    from tasksmith.sections import SectionsConfig

__all__ = [
    "InvalidSettingsError",
    "Settings",
    "local_today",
    "local_tz",
    "parse_hhmm",
    "set_settings",
    "settings",
    "settings_installed",
]

_settings: Settings | None = None

_QUIET_HOURS_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class InvalidSettingsError(TasksmithError, ValueError):
    code = "INVALID_SETTINGS"


def parse_hhmm(s: str) -> tuple[int, int]:
    m = _QUIET_HOURS_TIME_RE.match(s.strip())
    if not m:
        raise InvalidValueError(
            f"Not in HH:MM format: {s!r}",
            hint="use 24-hour HH:MM, for example 22:00",
        )
    return int(m.group(1)), int(m.group(2))


def _invalid(name: str, value: Any, reason: str) -> InvalidSettingsError:
    return InvalidSettingsError(f"{name}: {reason}", details={"field": name, "value": value})


def _is_hhmm(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parse_hhmm(value)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, kw_only=True)
class Settings:
    """Runtime settings; ``__post_init__`` raises ``InvalidSettingsError`` on a bad value.

    Accepted shapes:

    - ``executor_kinds``: no ``"skill"`` key.
    - ``timezone``: a ``str`` that ``zoneinfo.ZoneInfo`` loads.
    - ``remind_after_hours``: ``int`` (not ``bool``) >= 1.
    - ``remind_max_count``: ``int`` (not ``bool``) >= 0.
    - ``review_daily_cap``: ``int`` (not ``bool``) >= 0.
    - ``quiet_hours``: ``None`` or a tuple / list of two ``HH:MM`` strings.
    - ``digest_at``: ``None`` or one ``HH:MM`` string.
    - ``probes``: no built-in probe name.
    """

    state_dir: Path
    project_id: str | None
    executor_exists: Callable[[str], bool]
    executor_kinds: Mapping[str, ExecutorKind] = field(default_factory=dict)
    request_channel_id: str | None = None
    timezone: str = "UTC"
    sections: SectionsConfig | None = None
    remind_after_hours: int = 24
    remind_max_count: int = 3
    review_daily_cap: int = 3
    quiet_hours: tuple[str, str] | None = None
    digest_at: str | None = None
    probes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if "skill" in self.executor_kinds:
            raise InvalidSettingsError(
                "executor_kinds must not contain 'skill': it is built in and cannot be "
                "replaced; use executor_exists and tasksmith.execution.set_executor()",
                details={"field": "executor_kinds", "value": "skill"},
            )
        self._check_timezone()
        for name, minimum in (("remind_after_hours", 1), ("remind_max_count", 0), ("review_daily_cap", 0)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise _invalid(name, value, f"must be an int >= {minimum}, got {value!r}")
        qh = self.quiet_hours
        if qh is not None and not (isinstance(qh, (tuple, list)) and len(qh) == 2 and all(map(_is_hhmm, qh))):
            raise _invalid("quiet_hours", qh, f"must be None or two HH:MM strings, got {qh!r}")
        if self.digest_at is not None and not _is_hhmm(self.digest_at):
            raise _invalid("digest_at", self.digest_at, f"must be None or an HH:MM string, got {self.digest_at!r}")
        from tasksmith.external import BUILTIN_PROBES

        for name in BUILTIN_PROBES:
            if name in self.probes:
                raise InvalidSettingsError(
                    f"probes must not contain {name!r}: built-in probes cannot be "
                    "replaced; register the probe under another name",
                    details={"field": "probes", "value": name},
                )

    def _check_timezone(self) -> None:
        value = self.timezone
        if not isinstance(value, str):
            raise _invalid("timezone", value, f"must be a time zone name, got {value!r}")
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
            raise _invalid("timezone", value, f"unknown time zone {value!r} ({exc})") from exc


def settings() -> Settings:
    if _settings is None:
        raise NotConfiguredError(
            "tasksmith Settings is not set; call tasksmith.settings.set_settings(...) first.",
            hint=(
                "call tasksmith.settings.set_settings(Settings(...)) "
                "or pass --root on the CLI"
            ),
        )
    return _settings


def set_settings(value: Settings | None) -> None:
    global _settings
    _settings = value


def settings_installed() -> bool:
    return _settings is not None


def local_tz() -> ZoneInfo:
    return ZoneInfo(settings().timezone)


def local_today() -> date:
    return datetime.now(local_tz()).date()
