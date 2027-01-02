"""tasksmith AI node execution via ghdag (LLM + finish shell jobs)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ghdag.io import extract_uuid
from ghdag.llm import PERMISSIONS
from ghdag.pipeline import (
    AuditContext,
    InlineOrderBuilder,
    TaskQueue,
    read_result,
    wait_result,
)
from ghdag.workflow import StepConfig

from tasksmith.errors import InvalidValueError, TasksmithError
from tasksmith.runtime import NotConfiguredError

_EXECUTOR_REF_RE = re.compile(r"^([a-z][a-z0-9_-]*):(\S+)$")
_log = logging.getLogger(__name__)

__all__ = [
    "EngineFailed",
    "EngineUnavailable",
    "Executor",
    "ExecutorKind",
    "GhdagExecutor",
    "GhdagThinker",
    "QuotaSetupError",
    "Thinker",
    "executor",
    "executor_kind",
    "parse_executor",
    "set_executor",
    "set_thinker",
    "thinker",
]

_executor_override: Executor | None = None
_thinker_override: Thinker | None = None


class EngineUnavailable(TasksmithError):
    """No engine is available now (quota pause); retry later."""

    code = "ENGINE_UNAVAILABLE"


class EngineFailed(TasksmithError):
    """LLM job did not succeed or the result body is empty."""

    code = "ENGINE_FAILED"


def _enqueued_uuid(records_json: Sequence[str]) -> str:
    uid = extract_uuid(records_json[0]) if records_json else None
    if uid is None:
        raise EngineFailed("enqueue reply has no uuid")
    return uid


class QuotaSetupError(TasksmithError):
    """ghdag quota gate cannot be imported or used."""

    code = "QUOTA_SETUP"


class Thinker(Protocol):
    """LLM surface used for judgment-style prompts."""

    def ask(self, prompt: str, *, weight: str, timeout: float) -> str:
        """Return model text for ``prompt``.

        The core currently calls with ``weight="light"`` and ``timeout=600``.
        """


def thinker() -> Thinker:
    if _thinker_override is not None:
        return _thinker_override
    raise NotConfiguredError(
        "tasksmith Thinker is not configured; call tasksmith.execution.set_thinker()",
        hint=(
            "call tasksmith.execution.set_thinker(...) or pass --route on the CLI"
        ),
    )


def set_thinker(impl: Thinker | None) -> None:
    global _thinker_override
    _thinker_override = impl


@dataclass(frozen=True)
class ExecutorKind:
    exists: Callable[[str], bool]
    executor: Executor
    names: Callable[[], Sequence[str]] | None = None

    def __post_init__(self) -> None:
        if not callable(self.exists):
            raise InvalidValueError(
                f"ExecutorKind.exists must be callable, got {self.exists!r}",
                hint="pass exists(name: str) -> bool",
                details={"field": "exists"},
            )
        if self.names is not None and not callable(self.names):
            raise InvalidValueError(
                f"ExecutorKind.names must be callable, got {self.names!r}",
                hint="pass names() -> Sequence[str], or leave names as None",
                details={"field": "names"},
            )

    def __new__(cls, *args: object, **kwargs: object) -> ExecutorKind:
        if "relaxed_design_doc" in kwargs or (
            len(args) >= 3 and isinstance(args[2], bool)
        ):
            raise TypeError(
                "relaxed_design_doc: the field was removed; write tasks that pass "
                "the design-doc gates (acceptance criteria and deliverable location) "
                "instead"
            )
        return object.__new__(cls)


def _check_route(
    entries: Sequence[tuple[str, str]], *, where: str
) -> tuple[tuple[str, str], ...]:
    """Check each route entry is an (engine, model) pair with a registered engine."""
    from ghdag.llm import ENGINE_SPECS

    checked: list[tuple[str, str]] = []
    for i, entry in enumerate(entries):
        if (
            not isinstance(entry, (tuple, list))
            or len(entry) != 2
            or not all(isinstance(item, str) for item in entry)
            or not entry[0].strip()
        ):
            raise InvalidValueError(
                f"{where}[{i}] must be an (engine, model) pair of strings, got {entry!r}",
                hint=(
                    'write each entry as ("ENGINE", "MODEL"), or --route '
                    'ENGINE[:MODEL] on the CLI; the model may be ""'
                ),
                details={"field": where, "index": i},
            )
        engine, model = entry
        if engine not in ENGINE_SPECS:
            raise InvalidValueError(
                f"{where}[{i}]: unknown engine {engine!r}",
                hint=(
                    f"registered engines: {', '.join(sorted(ENGINE_SPECS))}; "
                    "add others with ghdag engine_modules or register_engine"
                ),
                details={"field": where, "index": i, "value": engine},
            )
        checked.append((engine, model))
    return tuple(checked)


def parse_executor(raw: str) -> tuple[str, str] | None:
    """Parse ``<kind>:<name>``; return None when the shape does not match."""
    text = (raw or "").strip()
    match = _EXECUTOR_REF_RE.fullmatch(text)
    if not match:
        return None
    return match.group(1), match.group(2)


class _DefaultSkillExecutorProxy:
    """Defer ``executor()`` until used/submit/failure so gates work before set_executor."""

    def used(self, idempotency_key: str) -> bool:
        return executor().used(idempotency_key)

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        return executor().submit(
            task_id,
            prompt,
            idempotency_key=idempotency_key,
            meta_digest=meta_digest,
        )

    def failure(self, idempotency_key: str) -> str | None:
        return executor().failure(idempotency_key)

    def finish_retry(self, idempotency_key: str) -> tuple[Path, str] | None:
        retry = getattr(executor(), "finish_retry", None)
        if not callable(retry):
            return None
        return retry(idempotency_key)  # type: ignore[no-any-return]

    @property
    def permission(self) -> str | None:
        try:
            ex = executor()
        except NotConfiguredError:
            return None
        name = getattr(ex, "permission", None)
        return name if isinstance(name, str) and name else None


def executor_kind(kind: str) -> ExecutorKind | None:
    """Map a kind string to ExecutorKind, or None when the kind is not registered."""
    from tasksmith.settings import settings

    if kind == "skill":
        return ExecutorKind(
            exists=settings().executor_exists,
            executor=_DefaultSkillExecutorProxy(),
        )
    return settings().executor_kinds.get(kind)


class Executor(Protocol):
    """Enqueue or run AI work for a DAG node."""

    def used(self, idempotency_key: str) -> bool:
        """Return whether ``idempotency_key`` already consumed a submission slot.

        After returning ``True`` once for a key, implementations must keep
        returning ``True`` for that key. The core may call this many times per
        node when deciding generations.
        """

    def submit(
        self, task_id: str, prompt: str, *, idempotency_key: str, meta_digest: str
    ) -> str | None:
        """Start work or report the key as already used.

        Return a job identifier string on success, or ``None`` only when a
        submission for ``idempotency_key`` is already in flight and ``used``
        would return ``True`` for that key. When there is another reason not
        to submit, raise an exception instead of returning ``None`` while the
        key is unused; tick will move the node to BLOCKED if ``None`` is
        returned but ``used`` is ``False``. Executors on ghdag should pass the
        LLM job result path into ``finish_node``; tasksmith reads job outcome
        and body via ``read_result``. Executors not on ghdag pass a file they
        wrote and include ``PIPELINE_STATUS: DONE`` or ``PIPELINE_STATUS:
        BLOCKED`` lines (a tasksmith convention, not a ghdag requirement).
        """

    def failure(self, idempotency_key: str) -> str | None:
        """Return a failure reason when a prior submission for the key failed.

        The core catches ``RuntimeError`` from executor calls; other exceptions
        propagate. Return ``None`` when there is no recorded failure.
        """


def executor() -> Executor:
    if _executor_override is not None:
        return _executor_override
    raise NotConfiguredError(
        "tasksmith Executor is not configured; call tasksmith.execution.set_executor()",
        hint=(
            "call tasksmith.execution.set_executor(...) or pass --route on the CLI"
        ),
    )


def set_executor(impl: Executor | None) -> None:
    global _executor_override
    _executor_override = impl


class GhdagExecutor:
    """Enqueue LLM + finish-node shell jobs through ghdag's public pipeline API."""

    def __init__(
        self,
        *,
        queue_dir: Path,
        state_dir: Path,
        route: Sequence[tuple[str, str]],
        finish_template: str,
        permission: str = "readonly_observe",
    ) -> None:
        if not route:
            raise InvalidValueError(
                "route must not be empty",
                hint="pass at least one (engine, model) pair, for example --route claude:MODEL",
            )
        if permission not in PERMISSIONS:
            raise InvalidValueError(
                f"unknown permission {permission!r}; "
                f"allowed: {', '.join(sorted(PERMISSIONS))}",
                hint=f"use one of: {', '.join(sorted(PERMISSIONS))}",
            )
        self._permission = permission
        self._queue_dir = Path(queue_dir)
        self._state_dir = Path(state_dir)
        self._route = _check_route(route, where="route")
        self._finish_template = finish_template
        self._queue = TaskQueue(
            state_dir=self._state_dir,
            exec_jsonl_path=self._queue_dir / "exec.jsonl",
            queue_dir=str(self._queue_dir),
        )

    @property
    def route(self) -> tuple[tuple[str, str], ...]:
        return self._route

    @property
    def permission(self) -> str:
        return self._permission

    def used(self, idempotency_key: str) -> bool:
        return not self._queue.check_idempotency(idempotency_key)

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        if self.used(idempotency_key):
            return None
        engine, model = self._route[0]
        llm_template = prompt.replace("$", "$$")
        steps = [
            StepConfig(
                id="llm",
                template=llm_template,
                engine=engine,
                model=model,
                permission=self._permission,
            ),
            StepConfig(
                id="finish",
                template=self._finish_template,
                engine="shell",
                model=None,
                depends=["llm"],
            ),
        ]
        base_context = {
            "task_id": task_id,
            "meta_digest": meta_digest,
            "queue_dir": str(self._queue_dir),
            "permission": self._permission,
        }
        self._queue_dir.mkdir(parents=True, exist_ok=True)
        records_json = self._queue.enqueue(
            steps,
            base_context,
            idempotency_key=idempotency_key,
            audit_context=AuditContext(source="tasksmith-tick"),
            metadata={"tasksmith_gid": task_id, "tasksmith_meta_digest": meta_digest},
            order_builder=InlineOrderBuilder(),
        )
        return _enqueued_uuid(records_json)

    def finish_retry(self, idempotency_key: str) -> tuple[Path, str] | None:
        """Return ``(result_path, meta_digest)`` of a stored result whose ``finish`` step failed.

        Only when the ``llm`` step ended with ``success``, the ``finish`` step ended with a
        non-success outcome, the ``llm`` record has a ``result_path`` and the record carries
        a ``tasksmith_meta_digest`` annotation. Otherwise ``None`` (records enqueued before
        the digest was stored keep the ``failure`` behavior).
        """
        records = self._queue.find_records_by_idempotency_key(idempotency_key)
        done_dir = self._queue_dir / "done"
        llm_rec: dict | None = None
        finish_rec: dict | None = None
        for rec in records:
            step = (rec.get("annotations") or {}).get("step_name")
            if step == "llm":
                llm_rec = rec
            elif step == "finish":
                finish_rec = rec
        if llm_rec is None or finish_rec is None:
            return None
        llm_uid, finish_uid = llm_rec.get("uuid"), finish_rec.get("uuid")
        if not llm_uid or not finish_uid:
            return None
        llm_result = read_result(done_dir, self._queue_dir, str(llm_uid))
        if llm_result is None or llm_result.outcome != "success":
            return None
        finish_result = read_result(done_dir, self._queue_dir, str(finish_uid))
        if finish_result is None or finish_result.outcome == "success":
            return None
        result_path = llm_rec.get("result_path")
        digest = (llm_rec.get("annotations") or {}).get("tasksmith_meta_digest")
        if not isinstance(result_path, str) or not result_path:
            return None
        if not isinstance(digest, str) or not digest:
            return None
        return Path(result_path), digest

    def failure(self, idempotency_key: str) -> str | None:
        records = self._queue.find_records_by_idempotency_key(idempotency_key)
        if not records:
            return None
        done_dir = self._queue_dir / "done"
        ordered: list[tuple[str, dict]] = []
        for rec in records:
            step = str((rec.get("annotations") or {}).get("step_name") or "")
            ordered.append((step, rec))
        ordered.sort(key=lambda pair: (0 if pair[0] == "llm" else 1, pair[0]))
        for step, rec in ordered:
            uid = rec.get("uuid")
            if not uid:
                continue
            result = read_result(done_dir, self._queue_dir, str(uid))
            if result is None or result.outcome == "success":
                continue
            label = step or "unknown"
            return f"{label}: {result.done}"
        return None


def _engine_available(engine: str, quota_state_path: Path | None) -> bool:
    if quota_state_path is None:
        return True
    try:
        from ghdag.quota import QuotaGate
    except ImportError as exc:
        raise QuotaSetupError(
            "cannot import ghdag.quota.QuotaGate",
            details={"name": "ghdag.quota.QuotaGate"},
        ) from exc
    if not callable(getattr(QuotaGate, "snapshot", None)):
        raise QuotaSetupError(
            "ghdag.quota.QuotaGate.snapshot is not available",
            details={"name": "ghdag.quota.QuotaGate.snapshot"},
        )
    try:
        snap = QuotaGate(state_path=quota_state_path).snapshot()
    except (OSError, ValueError) as exc:
        _log.warning(
            "failed to read quota state at %s for engine %s: %s; "
            "fix or delete the quota state file; "
            "until then the engine is treated as available",
            quota_state_path,
            engine,
            exc,
        )
        return True
    eng = snap.engines.get(engine)
    return eng is None or eng.status == "available"


def _pick_route(
    routes: Sequence[tuple[str, str]],
    *,
    quota_state_path: Path | None,
) -> tuple[str, str]:
    for engine, model in routes:
        if _engine_available(engine, quota_state_path):
            return engine, model
    raise EngineUnavailable("all engines paused for route")


class GhdagThinker:
    """Enqueue a single LLM think step and wait synchronously for its result file."""

    def __init__(
        self,
        *,
        queue_dir: Path,
        state_dir: Path,
        routes: Mapping[str, Sequence[tuple[str, str]]],
        quota_state_path: Path | None = None,
    ) -> None:
        light = routes.get("light") or ()
        heavy = routes.get("heavy") or ()
        if not light or not heavy:
            raise InvalidValueError(
                "routes must include non-empty light and heavy",
                hint="pass routes with non-empty 'light' and 'heavy' lists",
            )
        checked_light = _check_route(light, where="routes['light']")
        checked_heavy = _check_route(heavy, where="routes['heavy']")
        self._queue_dir = Path(queue_dir)
        self._state_dir = Path(state_dir)
        self._routes = {
            "light": checked_light,
            "heavy": checked_heavy,
        }
        self._quota_state_path = quota_state_path
        self._queue = TaskQueue(
            state_dir=self._state_dir,
            exec_jsonl_path=self._queue_dir / "exec.jsonl",
            queue_dir=str(self._queue_dir),
        )

    @property
    def routes(self) -> dict[str, tuple[tuple[str, str], ...]]:
        return dict(self._routes)

    def ask(self, prompt: str, *, weight: str, timeout: float) -> str:
        if weight not in self._routes:
            raise InvalidValueError(
                f"weight must be light or heavy, got {weight!r}",
                hint="pass weight='light' or weight='heavy'",
            )
        engine, model = _pick_route(
            self._routes[weight],
            quota_state_path=self._quota_state_path,
        )
        llm_template = prompt.replace("$", "$$")
        steps = [
            StepConfig(
                id="think",
                template=llm_template,
                engine=engine,
                model=model,
                permission="text_only",
            ),
        ]
        self._queue_dir.mkdir(parents=True, exist_ok=True)
        records_json = self._queue.enqueue(
            steps,
            {},
            audit_context=AuditContext(source="tasksmith-thinker"),
            order_builder=InlineOrderBuilder(),
        )
        uid = _enqueued_uuid(records_json)
        done_dir = self._queue_dir / "done"
        try:
            result = wait_result(
                done_dir, self._queue_dir, uid, timeout=timeout
            )
        except TimeoutError:
            if not _engine_available(engine, self._quota_state_path):
                raise EngineUnavailable(
                    f"engine {engine} paused while waiting for think job"
                ) from None
            raise
        if result.outcome != "success":
            raise EngineFailed(f"{result.outcome}: {result.done}")
        if not result.body:
            raise EngineFailed(f"empty result body: {uid}")
        return result.body


