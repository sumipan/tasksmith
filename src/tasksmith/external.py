"""External-owner probes and body helpers (no state transitions)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any

from tasksmith.body import build_controlled_notes, parse_meta_field, update_meta_field
from tasksmith.errors import TasksmithError
from tasksmith.model import OwnerType, PipelineState, Violation
from tasksmith.settings import local_tz, parse_hhmm, settings

__all__ = [
    "BUILTIN_PROBES",
    "ExternalValueError",
    "Probe",
    "ProbeResult",
    "ProbeStatus",
    "external_violations",
    "format_check_at",
    "in_window",
    "new_external_body",
    "next_window_start",
    "parse_check_at",
    "parse_check_params",
    "resolve_probe",
]

_CHECK_AT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?:\:(\d{2}))?(?:Z|[+-]\d{2}:\d{2})?$"
)


class ExternalValueError(TasksmithError, ValueError):
    """A wrong external-task value such as check_at, check_window or probe status."""

    code = "INVALID_VALUE"


_CHECK_AT_HINT = (
    "pass a local time in YYYY-MM-DDTHH:MM form, such as 2026-01-31T09:00, "
    "optionally with Z or +HH:MM"
)
_CHECK_WINDOW_HINT = "pass check_window as HH:MM-HH:MM, such as 09:00-18:00"
_PROBE_STATUS_HINT = "return ProbeResult with status done, continue or speak"


class ProbeStatus(str, Enum):
    DONE = "done"
    CONTINUE = "continue"
    SPEAK = "speak"

    @classmethod
    def parse(cls, value: object) -> ProbeStatus:
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            try:
                return cls(normalized)
            except ValueError:
                pass
        raise ExternalValueError(
            f"ProbeResult.status must be one of done, continue, speak; got {value!r}",
            hint=_PROBE_STATUS_HINT,
        )


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of an external-owner probe invocation."""

    status: ProbeStatus
    report: str = ""
    notify: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", ProbeStatus.parse(self.status))


Probe = Callable[[dict[str, Any], dict[str, str]], ProbeResult]
"""Callable that inspects a task dict and control meta; must return ``ProbeResult``."""


def _parse_window(window: str) -> tuple[tuple[int, int], tuple[int, int]]:
    halves = window.strip().split("-")
    try:
        if len(halves) != 2 or any(h != h.strip() for h in halves):
            raise ExternalValueError(
                f"Not in HH:MM-HH:MM format: {window!r}", hint=_CHECK_WINDOW_HINT
            )
        return parse_hhmm(halves[0]), parse_hhmm(halves[1])
    except ValueError as exc:
        raise ExternalValueError(
            f"invalid check_window: {window!r}", hint=_CHECK_WINDOW_HINT
        ) from exc


def parse_check_at(value: str) -> datetime:
    """Parse check_at into an aware datetime (Settings.timezone when no offset)."""
    raw = (value or "").strip()
    if not raw:
        raise ExternalValueError("empty check_at", hint=_CHECK_AT_HINT)
    try:
        if "T" in raw and ("+" in raw[10:] or "-" in raw[10:] or raw.endswith("Z")):
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=local_tz())
            return dt
    except ValueError:
        pass
    m = _CHECK_AT_RE.match(raw)
    if not m:
        raise ExternalValueError(f"invalid check_at: {value!r}", hint=_CHECK_AT_HINT)
    y, mo, d = (int(x) for x in m.group(1).split("-"))
    hh, mm = int(m.group(2)), int(m.group(3))
    return datetime(y, mo, d, hh, mm, tzinfo=local_tz())


def format_check_at(dt: datetime) -> str:
    local = dt.astimezone(local_tz()).replace(second=0, microsecond=0)
    return local.strftime("%Y-%m-%dT%H:%M")


def _minutes_since_midnight(h: int, m: int) -> int:
    return h * 60 + m


def in_window(now: datetime, window: str) -> bool:
    """Whether ``now`` falls inside ``HH:MM-HH:MM`` in Settings.timezone."""
    (sh, sm), (eh, em) = _parse_window(window)
    local = now.astimezone(local_tz())
    now_min = _minutes_since_midnight(local.hour, local.minute)
    start = _minutes_since_midnight(sh, sm)
    end = _minutes_since_midnight(eh, em)
    if start <= end:
        return start <= now_min < end
    return now_min >= start or now_min < end


def next_window_start(now: datetime, window: str) -> datetime:
    """Next window opening strictly after ``now`` (minute resolution)."""
    (sh, sm), _ = _parse_window(window)
    local = now.astimezone(local_tz()).replace(second=0, microsecond=0)
    candidate = local.replace(hour=sh, minute=sm)
    if candidate <= local or in_window(local, window):
        candidate = candidate + timedelta(days=1)
    return candidate


def _time_probe(_task: dict[str, Any], params: dict[str, str]) -> ProbeResult:
    return ProbeResult(status=ProbeStatus.DONE, report=params.get("text", ""))


def _file_exists_probe(_task: dict[str, Any], params: dict[str, str]) -> ProbeResult:
    path = Path(params["path"]).expanduser()
    if path.exists():
        return ProbeResult(status=ProbeStatus.DONE)
    return ProbeResult(status=ProbeStatus.CONTINUE)


BUILTIN_PROBES: Mapping[str, Probe] = {
    "time": _time_probe,
    "file_exists": _file_exists_probe,
}


def resolve_probe(name: str) -> Probe | None:
    key = (name or "").strip()
    if not key:
        return None
    builtin = BUILTIN_PROBES.get(key)
    if builtin is not None:
        return builtin
    return settings().probes.get(key)


def _parse_check_params(raw: str | None) -> dict[str, str] | None:
    if raw is None or not str(raw).strip():
        return {}
    try:
        data = json.loads(str(raw).strip())
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    out: dict[str, str] = {}
    for k, v in data.items():
        if not isinstance(k, str) or not isinstance(v, str):
            return None
        out[k] = v
    return out


def _positive_int(raw: str | None) -> int | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        val = int(str(raw).strip())
    except ValueError:
        return None
    return val if val >= 1 else None


def external_violations(sections: dict[str, str]) -> list[Violation]:
    from tasksmith.language import language

    texts = language().violations
    violations: list[Violation] = []
    check = parse_meta_field(sections, "check")
    if not check or resolve_probe(check) is None:
        violations.append(
            Violation(
                rule_id="design_doc.external_check_unknown",
                message=texts["design_doc.external_check_unknown.detail"],
            )
        )
    check_at_raw = parse_meta_field(sections, "check_at")
    try:
        parse_check_at(check_at_raw or "")
    except ValueError:
        violations.append(
            Violation(
                rule_id="design_doc.external_meta_invalid",
                message=texts["design_doc.external_meta_invalid.detail"].format(field="check_at"),
            )
        )
    for field in ("check_every", "check_max"):
        if _positive_int(parse_meta_field(sections, field)) is None:
            violations.append(
                Violation(
                    rule_id="design_doc.external_meta_invalid",
                    message=texts["design_doc.external_meta_invalid.detail"].format(field=field),
                )
            )
    window = parse_meta_field(sections, "check_window")
    window_ok = True
    if window:
        try:
            _parse_window(window)
        except ValueError:
            window_ok = False
    if not window_ok:
        violations.append(
            Violation(
                rule_id="design_doc.external_meta_invalid",
                message=texts["design_doc.external_meta_invalid.detail"].format(
                    field="check_window"
                ),
            )
        )
    params_raw = parse_meta_field(sections, "check_params")
    if params_raw:
        parsed = _parse_check_params(params_raw)
        if parsed is None:
            violations.append(
                Violation(
                    rule_id="design_doc.external_meta_invalid",
                    message=texts["design_doc.external_meta_invalid.detail"].format(
                        field="check_params"
                    ),
                )
            )
    return violations


def new_external_body(
    *,
    objective: str,
    check: str,
    check_at: datetime,
    check_every: int = 60,
    check_max: int = 5,
    check_window: str | None = None,
    params: Mapping[str, str] | None = None,
    report_to: str | None = None,
    check_in_quiet: bool = False,
) -> str:
    """Build the body of an EXTERNAL task: ``owner: EXTERNAL``, ``state: READY``, ``flow: dag`` and the ``check*`` keys.

    ``check_at`` is written in ``Settings.timezone`` at minute precision, so ``Settings`` must be
    installed (else ``NotConfiguredError``). ``check_window``, ``params`` (one JSON object),
    ``report_to`` and ``check_in_quiet`` are written only when given.
    """
    body = build_controlled_notes(
        objective=objective,
        owner=OwnerType.EXTERNAL,
        state=PipelineState.READY,
        flow="dag",
    )
    body = update_meta_field(body, "check", check, create=True)
    body = update_meta_field(body, "check_at", format_check_at(check_at), create=True)
    body = update_meta_field(body, "check_every", str(check_every), create=True)
    body = update_meta_field(body, "check_max", str(check_max), create=True)
    body = update_meta_field(body, "_checks", "0", create=True)
    if check_window:
        body = update_meta_field(body, "check_window", check_window, create=True)
    if params:
        body = update_meta_field(
            body, "check_params", json.dumps(dict(params), ensure_ascii=False), create=True
        )
    if report_to:
        body = update_meta_field(body, "report_to", report_to, create=True)
    if check_in_quiet:
        body = update_meta_field(body, "check_in_quiet", "yes", create=True)
    return body


def parse_check_params(sections: dict[str, str]) -> dict[str, str]:
    """Return the ``check_params`` JSON object of ``sections``.

    ``sections`` comes from ``tasksmith.body.parse_sections``, not the body string.

    Returns ``{}`` when the key is missing or blank, and also ``{}`` when the value is malformed
    (not JSON, not an object, or a key or value that is not a string).
    """
    raw = parse_meta_field(sections, "check_params")
    parsed = _parse_check_params(raw)
    return parsed if parsed is not None else {}
