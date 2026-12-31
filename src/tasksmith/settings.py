"""Runtime settings the tasksmith core receives from the host (value injection)."""

from __future__ import annotations

import json
import os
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
    "HHMM_PATTERN",
    "SETTINGS_FILE_KEYS",
    "InvalidSettingsError",
    "Settings",
    "load_settings_file",
    "local_today",
    "local_tz",
    "parse_hhmm",
    "set_settings",
    "settings",
    "settings_from_mapping",
    "settings_installed",
]

_settings: Settings | None = None

HHMM_PATTERN: str = r"^([01]\d|2[0-3]):([0-5]\d)$"

_QUIET_HOURS_TIME_RE = re.compile(HHMM_PATTERN)

SETTINGS_FILE_KEYS: tuple[str, ...] = (
    "state_dir",
    "project_id",
    "request_channel_id",
    "timezone",
    "remind_after_hours",
    "remind_max_count",
    "review_daily_cap",
    "quiet_hours",
    "digest_at",
)

_ACCEPTED: dict[str, str] = {
    "state_dir": "a non-empty path string",
    "project_id": "a string or null",
    "request_channel_id": "a string or null",
    "timezone": 'an IANA time zone name that zoneinfo loads, for example "Asia/Tokyo"',
    "remind_after_hours": "an integer >= 1 (not a bool)",
    "remind_max_count": "an integer >= 0 (not a bool)",
    "review_daily_cap": "an integer >= 0 (not a bool)",
    "quiet_hours": 'null or a list of two 24-hour "HH:MM" strings, for example ["22:00", "08:00"]',
    "digest_at": 'null or one 24-hour "HH:MM" string',
    "executor_exists": "a callable exists(name: str) -> bool",
    "executor_kinds": "a mapping of kind name to ExecutorKind",
    "probes": "a mapping of probe name to a callable",
}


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
    return InvalidSettingsError(
        f"{name}: {reason}",
        hint=_ACCEPTED.get(name),
        details={"field": name, "value": value},
    )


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

    - ``executor_exists``: a callable.
    - ``executor_kinds``: a mapping of ``ExecutorKind`` values; no ``"skill"`` key.
    - ``timezone``: a ``str`` that ``zoneinfo.ZoneInfo`` loads.
    - ``remind_after_hours``: ``int`` (not ``bool``) >= 1.
    - ``remind_max_count``: ``int`` (not ``bool``) >= 0.
    - ``review_daily_cap``: ``int`` (not ``bool``) >= 0.
    - ``quiet_hours``: ``None`` or a tuple / list of two ``HH:MM`` strings.
    - ``digest_at``: ``None`` or one ``HH:MM`` string.
    - ``probes``: a mapping of callables; no built-in probe name.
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
        from tasksmith.execution import ExecutorKind

        if not callable(self.executor_exists):
            raise _invalid(
                "executor_exists", self.executor_exists,
                f"must be callable, got {self.executor_exists!r}",
            )
        for name in ("executor_kinds", "probes"):
            value = getattr(self, name)
            if not isinstance(value, Mapping):
                raise _invalid(name, value, f"must be a mapping, got {type(value).__name__}")
        for key, kind in self.executor_kinds.items():
            if not isinstance(kind, ExecutorKind):
                raise InvalidSettingsError(
                    f"executor_kinds[{key!r}]: must be an ExecutorKind, got {type(kind).__name__}",
                    hint=_ACCEPTED["executor_kinds"],
                    details={"field": "executor_kinds", "key": key, "value": kind},
                )
        for key, probe in self.probes.items():
            if not callable(probe):
                raise InvalidSettingsError(
                    f"probes[{key!r}]: must be callable, got {type(probe).__name__}",
                    hint=_ACCEPTED["probes"],
                    details={"field": "probes", "key": key, "value": probe},
                )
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


def settings_from_mapping(
    raw: object,
    *,
    executor_exists: Callable[[str], bool],
    executor_kinds: Mapping[str, ExecutorKind] | None = None,
    probes: Mapping[str, Any] | None = None,
    sections: SectionsConfig | None = None,
    state_dir: str | os.PathLike[str] | None = None,
    base_dir: str | os.PathLike[str] | None = None,
) -> Settings:
    """Build ``Settings`` from a decoded settings file; never installs it."""
    if not isinstance(raw, dict):
        raise InvalidSettingsError(
            "settings root must be an object",
            hint=f"use a JSON object with these keys: {', '.join(SETTINGS_FILE_KEYS)}",
            details={"value": type(raw).__name__},
        )
    by_name = {str(k): v for k, v in raw.items()}
    unknown = sorted(k for k in by_name if k not in SETTINGS_FILE_KEYS)
    if unknown:
        raise InvalidSettingsError(
            f"unknown settings keys: {', '.join(unknown)}",
            hint=f"Allowed: {', '.join(sorted(SETTINGS_FILE_KEYS))}",
            details={"field": unknown[0], "value": by_name[unknown[0]], "keys": unknown},
        )
    kwargs: dict[str, Any] = {}
    if "state_dir" in by_name and state_dir is not None:
        raise InvalidSettingsError(
            "state_dir: given both in the file and as the state_dir keyword",
            hint="set state_dir in only one place: the file or the state_dir keyword",
            details={"field": "state_dir", "value": by_name["state_dir"]},
        )
    if "state_dir" in by_name:
        value = by_name["state_dir"]
        if not isinstance(value, str) or not value:
            raise _invalid("state_dir", value, f"must be a non-empty string, got {value!r}")
        path = Path(value)
        if base_dir is not None and not path.is_absolute():
            path = Path(base_dir) / value
        kwargs["state_dir"] = path
    elif state_dir is not None:
        kwargs["state_dir"] = Path(state_dir)
    else:
        raise InvalidSettingsError(
            "state_dir: not set",
            hint="set state_dir in the file or pass state_dir=...",
            details={"field": "state_dir", "value": None},
        )
    kwargs["project_id"] = None
    for name in ("project_id", "request_channel_id"):
        if name in by_name:
            value = by_name[name]
            if value is not None and not isinstance(value, str):
                raise _invalid(name, value, f"must be a string or null, got {value!r}")
            kwargs[name] = value
    for name in ("timezone", "remind_after_hours", "remind_max_count", "review_daily_cap", "digest_at"):
        if name in by_name:
            kwargs[name] = by_name[name]
    if "quiet_hours" in by_name:
        qh = by_name["quiet_hours"]
        kwargs["quiet_hours"] = tuple(qh) if isinstance(qh, list) else qh
    kwargs["executor_exists"] = executor_exists
    for name, value in (("executor_kinds", executor_kinds), ("probes", probes), ("sections", sections)):
        if value is not None:
            kwargs[name] = value
    return Settings(**kwargs)


def load_settings_file(
    path: str | os.PathLike[str],
    *,
    executor_exists: Callable[[str], bool],
    executor_kinds: Mapping[str, ExecutorKind] | None = None,
    probes: Mapping[str, Any] | None = None,
    sections: SectionsConfig | None = None,
    state_dir: str | os.PathLike[str] | None = None,
) -> Settings:
    """Read a JSON settings file and return the checked ``Settings`` (not installed)."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise InvalidSettingsError(
            f"settings file not found: {path}",
            hint="create the file or pass the correct path",
            details={"path": str(path)},
        ) from exc
    except UnicodeDecodeError as exc:
        raise InvalidSettingsError(
            f"settings file is not valid UTF-8: {path}",
            hint="save the file as UTF-8",
            details={"path": str(path)},
        ) from exc
    except OSError as exc:
        raise InvalidSettingsError(
            f"cannot read settings file: {path}",
            hint="make the file readable",
            details={"path": str(path), "reason": str(exc)},
        ) from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidSettingsError(
            f"settings file is not valid JSON: {exc}",
            hint="fix the JSON syntax at the given line and column",
            details={"path": str(path), "line": exc.lineno, "column": exc.colno},
        ) from exc
    try:
        return settings_from_mapping(
            raw,
            executor_exists=executor_exists,
            executor_kinds=executor_kinds,
            probes=probes,
            sections=sections,
            state_dir=state_dir,
            base_dir=p.parent,
        )
    except InvalidSettingsError as exc:
        exc.details.setdefault("path", str(path))
        raise
