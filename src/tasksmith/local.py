"""Local file-backed TaskStore implementation."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ghdag.io import atomic_write_text

from tasksmith._filelock import file_lock
from tasksmith.events import utc_now_iso
from tasksmith.store import (
    TaskDataCorruptError,
    TaskNotFoundError,
    TaskStoreError,
    reject_removed_store_kwargs,
)

__all__ = ["LocalTaskStore"]


def _require_issued_gid(task_gid: object) -> str:
    """Return ``task_gid`` when it has the form of an id this store issues.

    Issued ids are ``str(int)`` of a positive counter value; anything else
    (paths, leading zeros, signs, non-ASCII digits) is reported as not found.
    """
    if (
        isinstance(task_gid, str)
        and task_gid.isascii()
        and task_gid.isdigit()
        and not task_gid.startswith("0")
    ):
        return task_gid
    raise TaskNotFoundError(str(task_gid))


def _raw_body(raw: dict) -> str:
    if "body" in raw:
        return raw.get("body") or ""
    html_notes = raw.get("html_notes")
    if isinstance(html_notes, str) and html_notes:
        return html_notes
    notes = raw.get("notes")
    if isinstance(notes, str) and notes:
        return notes
    return ""


_STR: tuple[type, ...] = (str,)
_STR_OR_NULL: tuple[type, ...] = (str, type(None))
_TASK_KEY_TYPES: dict[str, tuple[tuple[type, ...], str]] = {
    "gid": (_STR, "a string"),
    "name": (_STR, "a string"),
    **{
        key: (_STR_OR_NULL, "a string or null")
        for key in (
            "body", "html_notes", "notes", "completed_at", "due_on", "project",
            "section", "parent", "created_at", "modified_at",
        )
    },
    "completed": ((bool, type(None)), "a boolean or null"),
}


def _check_task_shape(raw: Any, path: Path, task_gid: str) -> dict:
    details = {"gid": task_gid, "path": str(path)}
    if not isinstance(raw, dict):
        raise TaskDataCorruptError(
            f"task file is not a JSON object: {path}",
            hint="repair or replace the named task file",
            details={**details, "expected": "object"},
        )
    for key, (types, expected) in _TASK_KEY_TYPES.items():
        if key in raw and not isinstance(raw[key], types):
            raise TaskDataCorruptError(
                f"task file key {key} must be {expected}, got {type(raw[key]).__name__}: {path}",
                hint=f"repair the value of {key} in the named task file",
                details={**details, "key": key, "expected": expected},
            )
    return raw


def _load_task_json(path: Path, task_gid: str) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise TaskDataCorruptError(
            f"task file is not valid JSON: {path}",
            hint="repair or replace the named task file",
            details={"gid": task_gid, "path": str(path)},
        ) from exc
    return _check_task_shape(raw, path, task_gid)


class LocalTaskStore:
    """TaskStore backed by ``<root>/.tasks/`` on disk."""

    def __init__(self, root: Path | str, *, actor_name: str = "tasksmith-local") -> None:
        self._root = Path(root)
        self._actor_name = actor_name
        self._tasks_root = self._root / ".tasks"
        self._tasks_dir = self._tasks_root / "tasks"
        self._counter_path = self._tasks_root / "counter"
        self._lock_path = self._tasks_root / "lock"

    def ai_actor_names(self) -> frozenset[str]:
        return frozenset({self._actor_name})

    def get_task(self, task_gid: str) -> dict:
        _require_issued_gid(task_gid)
        raw = self._read_raw_task(task_gid)
        return self._public_task(task_gid, raw, include_subtasks=not raw.get("parent"))

    def list_tasks(self, project_gid: str | None = None) -> list[dict]:
        """List top-level tasks from disk.

        Unlike the remote Asana store, ``project_gid=None`` returns tasks from
        every project folder (no default-project filter). Tasks with a ``parent``
        field are omitted from this list and only appear under ``subtasks``.
        """
        if not self._tasks_dir.is_dir():
            return []
        items: list[dict] = []
        for path in self._tasks_dir.glob("*.json"):
            task_gid = path.stem
            raw = self._read_raw_task(task_gid)
            if raw.get("parent"):
                continue
            if project_gid is not None and raw.get("project") != project_gid:
                continue
            items.append(self._public_task(task_gid, raw, include_subtasks=True))
        items.sort(key=lambda row: int(row["gid"]))
        return items

    def get_task_stories(self, task_gid: str) -> list[dict]:
        _require_issued_gid(task_gid)
        self._require_task_file(task_gid)
        path = self._stories_path(task_gid)
        if not path.is_file():
            return []
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise TaskDataCorruptError(
                f"comment file is not valid UTF-8: {path}",
                hint="repair or remove the named comment file",
                details={"gid": task_gid, "path": str(path)},
            ) from exc
        stories: list[dict] = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                story = json.loads(line)
            except ValueError as exc:
                raise TaskDataCorruptError(
                    f"comment file has invalid JSON at line {lineno}: {path}",
                    hint=f"repair or remove line {lineno} of the named comment file",
                    details={"gid": task_gid, "path": str(path), "line": lineno},
                ) from exc
            if not isinstance(story, dict):
                raise TaskDataCorruptError(
                    f"comment file has invalid JSON at line {lineno}: {path}",
                    hint=f"repair or remove line {lineno} of the named comment file",
                    details={"gid": task_gid, "path": str(path), "line": lineno},
                )
            stories.append(story)
        return stories

    def create_task(
        self,
        name: str,
        *,
        project_gid: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
        **removed: object,
    ) -> str:
        reject_removed_store_kwargs("create_task", removed)
        return self._create_task_record(
            name,
            parent=None,
            project_gid=project_gid,
            due_on=due_on,
            section_gid=section_gid,
            body=body,
        )

    def create_subtask(
        self,
        parent_gid: str,
        name: str,
        *,
        project_gid: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
        **removed: object,
    ) -> str:
        reject_removed_store_kwargs("create_subtask", removed)
        _require_issued_gid(parent_gid)
        self._require_task_file(parent_gid)
        return self._create_task_record(
            name,
            parent=parent_gid,
            project_gid=project_gid,
            due_on=due_on,
            section_gid=section_gid,
            body=body,
        )

    def update_task(
        self,
        task_gid: str,
        *,
        name: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
        completed: bool | None = None,
    ) -> None:
        _require_issued_gid(task_gid)
        with self._locked():
            raw = self._read_raw_task(task_gid)
            description_changed = False
            if body is not None and body != _raw_body(raw):
                raw["body"] = body
                description_changed = True
            if name is not None:
                raw["name"] = name
            if due_on is not None:
                raw["due_on"] = due_on
            if section_gid is not None:
                raw["section"] = section_gid
            if completed is not None:
                if completed:
                    if not raw.get("completed"):
                        raw["completed_at"] = utc_now_iso()
                    raw["completed"] = True
                else:
                    raw["completed"] = False
                    raw["completed_at"] = None
            raw["modified_at"] = utc_now_iso()
            self._write_raw_task(task_gid, raw)
            if description_changed:
                self._append_story_locked(
                    task_gid,
                    story_type="system",
                    text="changed the description",
                )

    def add_comment(self, task_gid: str, text: str) -> None:
        _require_issued_gid(task_gid)
        with self._locked():
            self._require_task_file(task_gid)
            self._append_story_locked(task_gid, story_type="comment", text=text)

    def _create_task_record(
        self,
        name: str,
        *,
        parent: str | None,
        project_gid: str | None,
        due_on: str | None,
        section_gid: str | None,
        body: str | None,
    ) -> str:
        with self._locked():
            task_gid = self._allocate_id_locked()
            now = utc_now_iso()
            record = {
                "gid": task_gid,
                "name": name,
                "body": body if body is not None else "",
                "completed": False,
                "completed_at": None,
                "due_on": due_on,
                "project": project_gid,
                "section": section_gid,
                "parent": parent,
                "assignee": None,
                "created_at": now,
                "modified_at": now,
            }
            self._write_raw_task(task_gid, record)
            return task_gid

    def _public_task(self, task_gid: str, raw: dict, *, include_subtasks: bool) -> dict:
        parent = raw.get("parent")
        parent_pub = {"gid": parent} if parent else None
        path = self._task_path(task_gid)
        completed = bool(raw.get("completed"))
        completed_at: str | None
        if completed:
            completed_at = raw.get("completed_at") or raw.get("modified_at")
        else:
            completed_at = None
        public: dict[str, Any] = {
            "gid": task_gid,
            "name": raw.get("name", ""),
            "completed": completed,
            "completed_at": completed_at,
            "due_on": raw.get("due_on"),
            "body": _raw_body(raw),
            "permalink_url": path.resolve().as_uri(),
            "parent": parent_pub,
            "section_gid": raw.get("section"),
        }
        if include_subtasks:
            public["subtasks"] = self._direct_subtasks(task_gid)
        return public

    def _direct_subtasks(self, parent_gid: str) -> list[dict]:
        if not self._tasks_dir.is_dir():
            return []
        children: list[dict] = []
        for path in self._tasks_dir.glob("*.json"):
            child_gid = path.stem
            raw = _load_task_json(path, child_gid)
            if raw.get("parent") != parent_gid:
                continue
            children.append(self._public_task(child_gid, raw, include_subtasks=False))
        children.sort(key=lambda row: int(row["gid"]))
        return children

    def _task_path(self, task_gid: str) -> Path:
        return self._tasks_dir / f"{task_gid}.json"

    def _stories_path(self, task_gid: str) -> Path:
        return self._tasks_dir / f"{task_gid}.stories.jsonl"

    def _require_task_file(self, task_gid: str) -> None:
        if not self._task_path(task_gid).is_file():
            raise TaskNotFoundError(task_gid)

    def _read_raw_task(self, task_gid: str) -> dict:
        self._require_task_file(task_gid)
        return _load_task_json(self._task_path(task_gid), task_gid)

    def _write_raw_task(self, task_gid: str, data: dict) -> None:
        path = self._task_path(task_gid)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json(path, data)

    def _write_json(self, path: Path, data: Any) -> None:
        self._write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    def _write_text_atomic(self, path: Path, content: str) -> None:
        atomic_write_text(path, content)

    def _append_story_locked(self, task_gid: str, *, story_type: str, text: str) -> None:
        story = {
            "gid": self._allocate_id_locked(),
            "type": story_type,
            "text": text,
            "created_at": utc_now_iso(),
            "created_by": {"name": self._actor_name},
        }
        path = self._stories_path(task_gid)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(story, ensure_ascii=False) + "\n")

    def _allocate_id_locked(self) -> str:
        self._tasks_root.mkdir(parents=True, exist_ok=True)
        raw = self._counter_path.read_text(encoding="utf-8").strip() if self._counter_path.exists() else "0"
        current = int(raw or "0")
        nxt = current + 1
        self._write_text_atomic(self._counter_path, f"{nxt}\n")
        return str(nxt)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with file_lock(
            self._lock_path,
            timeout=30.0,
            error=lambda p: TaskStoreError(f"timed out waiting for lock at {p}"),
        ):
            yield
