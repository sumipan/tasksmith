"""Pending map: human-channel ref -> loop / question metadata.

Persists to ``<Settings.state_dir>/pending.json``. Hosts map request refs
from ``HumanChannel.ask`` to loop identifiers while humans respond.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ghdag.io import atomic_write_text

from tasksmith._filelock import seen_lock
from tasksmith.body import is_controlled_notes, remove_meta_field
from tasksmith.errors import TasksmithError
from tasksmith.runtime import task_store
from tasksmith.settings import settings

_PENDING_HINT = "fix or move the file; a missing file is treated as empty"


class PendingStateError(TasksmithError):
    """Raised when ``pending.json`` exists but cannot be used."""

    code = "PENDING_STATE"


__all__ = [
    "PendingLoop",
    "PendingStateError",
    "clear_question",
    "clear_review_request",
    "find_by_loop_id",
    "lookup",
    "pending_path",
    "register",
    "set_question",
    "unregister",
]


def pending_path() -> Path:
    return settings().state_dir / "pending.json"


@dataclass(frozen=True)
class PendingLoop:
    loop_id: str
    question_id: str | None = None


def _load_map() -> dict[str, Any]:
    path = pending_path()
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise PendingStateError(
            f"cannot read pending map ({path}): {e}",
            hint=_PENDING_HINT,
            details={"path": str(path), "reason": "read"},
        ) from e
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise PendingStateError(
            f"cannot parse pending map ({path}): {e}",
            hint=_PENDING_HINT,
            details={"path": str(path), "reason": "parse"},
        ) from e
    if not isinstance(raw, dict):
        raise PendingStateError(
            f"invalid pending map type ({path}): expected dict, got {type(raw)!r}",
            hint=_PENDING_HINT,
            details={"path": str(path), "reason": "type"},
        ) from None
    return raw


def _atomic_write(data: dict[str, Any]) -> None:
    path = pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _entry_from_raw(path: Path, key: str, raw: Any) -> PendingLoop:
    def bad(reason: str, what: str) -> PendingStateError:
        return PendingStateError(
            f"invalid pending entry {key!r} ({path}): {what}",
            hint="fix or remove the named entry in pending.json",
            details={"path": str(path), "key": key, "reason": reason},
        )

    if not isinstance(raw, dict):
        raise bad("entry_type", "expected an object")
    loop_id = raw.get("loop_id")
    if not isinstance(loop_id, str) or not loop_id:
        raise bad("loop_id", "loop_id must be a non-empty string")
    qid = raw.get("question_id")
    if qid is not None and not isinstance(qid, str):
        raise bad("question_id", "question_id must be a string or null")
    return PendingLoop(loop_id=loop_id, question_id=qid or None)


def _delivered_ids(entry: dict[str, Any]) -> list[str]:
    raw = entry.get("delivered_event_ids")
    if not isinstance(raw, list):
        return []
    return [x for x in raw if isinstance(x, str) and x]


def register(ref: str, loop_id: str) -> None:
    with seen_lock(pending_path()):
        data = _load_map()
        existing = data.get(ref)
        delivered_event_ids = _delivered_ids(existing) if isinstance(existing, dict) else []
        data[ref] = {
            "loop_id": loop_id,
            "question_id": None,
            "delivered_event_ids": delivered_event_ids,
        }
        _atomic_write(data)


def set_question(ref: str, question_id: str) -> None:
    with seen_lock(pending_path()):
        data = _load_map()
        entry = data.get(ref)
        if not isinstance(entry, dict):
            return
        entry = dict(entry)
        entry["question_id"] = question_id
        data[ref] = entry
        _atomic_write(data)


def lookup(ref: str) -> PendingLoop | None:
    data = _load_map()
    if ref not in data:
        return None
    return _entry_from_raw(pending_path(), ref, data[ref])


def find_by_loop_id(loop_id: str) -> str | None:
    """Return the ref matching ``loop_id``, or None."""
    if not loop_id:
        return None
    data = _load_map()
    path = pending_path()
    for k, raw in data.items():
        entry = _entry_from_raw(path, k, raw)
        if entry.loop_id != loop_id:
            continue
        if k:
            return k
    return None


def clear_question(ref: str) -> None:
    with seen_lock(pending_path()):
        data = _load_map()
        entry = data.get(ref)
        if not isinstance(entry, dict):
            return
        entry = dict(entry)
        entry["question_id"] = None
        data[ref] = entry
        _atomic_write(data)


def unregister(ref: str) -> None:
    with seen_lock(pending_path()):
        data = _load_map()
        if ref not in data:
            return
        del data[ref]
        _atomic_write(data)


def clear_review_request(task_gid: str) -> None:
    """Clear the `_review_requested` line and the pending review request of a node that became READY."""
    task = task_store().get_task(task_gid)
    body = task.get("body")
    if isinstance(body, str) and is_controlled_notes(body):
        new_body = remove_meta_field(body, "_review_requested")
        if new_body != body:
            task_store().update_task(task_gid, body=new_body)
    ref = find_by_loop_id(f"tasksmith:{task_gid}")
    if ref is not None:
        clear_question(ref)
        unregister(ref)
