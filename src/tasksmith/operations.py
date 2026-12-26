"""Single registry of tasksmith CLI commands and MCP tools."""

from __future__ import annotations

from dataclasses import dataclass

from tasksmith.errors import TasksmithError

__all__ = ["OPERATIONS"]

_OPERATOR_REASON = "operator command; run by the scheduler, not by agents"
_SCHEMA_REASON = (
    "MCP callers get the item schema from tools/list; "
    "the sections file is operator configuration"
)


@dataclass(frozen=True)
class Operation:
    name: str
    summary: str
    kind: str
    cli: tuple[str, ...]
    mcp: str | None
    not_on_mcp: str = ""

    def __post_init__(self) -> None:
        if self.kind not in ("read", "write", "destructive"):
            raise TasksmithError(
                f"invalid kind for {self.name!r}: {self.kind!r}",
                hint="this is a bug in tasksmith; please report it",
            )
        if not self.cli:
            raise TasksmithError(
                f"cli path must not be empty for {self.name!r}",
                hint="this is a bug in tasksmith; please report it",
            )
        if self.mcp is None and not self.not_on_mcp.strip():
            raise TasksmithError(
                f"not_on_mcp is required when mcp is None for {self.name!r}",
                hint="this is a bug in tasksmith; please report it",
            )


OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="fields",
        summary="List task field definitions (read-only).",
        kind="read",
        cli=("fields",),
        mcp="tasksmith_fields",
    ),
    Operation(
        name="schema-list",
        summary="List bundled JSON Schemas for hand-written input files (read-only).",
        kind="read",
        cli=("schema", "list"),
        mcp=None,
        not_on_mcp=_SCHEMA_REASON,
    ),
    Operation(
        name="schema-show",
        summary="Print one bundled JSON Schema (read-only).",
        kind="read",
        cli=("schema", "show"),
        mcp=None,
        not_on_mcp=_SCHEMA_REASON,
    ),
    Operation(
        name="list",
        summary=(
            "List tasks (read-only). Use returned gids with other tools. "
            "Optional dry_run is not applicable."
        ),
        kind="read",
        cli=("list",),
        mcp="tasksmith_list",
    ),
    Operation(
        name="show",
        summary="Show one task by gid (read-only). Discover gids with tasksmith_list.",
        kind="read",
        cli=("show",),
        mcp="tasksmith_show",
    ),
    Operation(
        name="tags",
        summary="Summarize tasks grouped by tag (read-only).",
        kind="read",
        cli=("tags",),
        mcp="tasksmith_tags",
    ),
    Operation(
        name="intake",
        summary=(
            "Register tasks from intake items (writes the store). "
            "Set dry_run to preview without writing."
        ),
        kind="write",
        cli=("intake",),
        mcp="tasksmith_create",
    ),
    Operation(
        name="add",
        summary="Register a single task from CLI arguments.",
        kind="write",
        cli=("add",),
        mcp=None,
        not_on_mcp=(
            "single-item argument form of tasksmith_create; "
            "MCP callers pass one item in items"
        ),
    ),
    Operation(
        name="intake-seen",
        summary="Query intake seen state (read-only).",
        kind="read",
        cli=("intake-seen",),
        mcp="tasksmith_intake_seen",
    ),
    Operation(
        name="external-add",
        summary=(
            "Create an EXTERNAL task (writes the store). "
            "Set dry_run to preview without writing."
        ),
        kind="write",
        cli=("external", "add"),
        mcp="tasksmith_external_add",
    ),
    Operation(
        name="update",
        summary=(
            "Patch task fields (writes the store). Discover gids with tasksmith_list. "
            "Set dry_run to preview without writing."
        ),
        kind="write",
        cli=("update",),
        mcp="tasksmith_update",
    ),
    Operation(
        name="done",
        summary="Mark a task done (writes the store). Set dry_run to preview without writing.",
        kind="destructive",
        cli=("done",),
        mcp="tasksmith_done",
    ),
    Operation(
        name="cancel",
        summary="Cancel a task (writes the store). Set dry_run to preview without writing.",
        kind="destructive",
        cli=("cancel",),
        mcp="tasksmith_cancel",
    ),
    Operation(
        name="reopen",
        summary="Reopen a task (writes the store). Set dry_run to preview without writing.",
        kind="write",
        cli=("reopen",),
        mcp="tasksmith_reopen",
    ),
    Operation(
        name="approve",
        summary=(
            "Approve a task in REVIEW and move it to READY (writes the store). "
            "Set dry_run to confirm the gid exists without writing."
        ),
        kind="destructive",
        cli=("approve",),
        mcp="tasksmith_approve",
    ),
    Operation(
        name="comment",
        summary="Append a comment (writes the store). Set dry_run to preview without writing.",
        kind="write",
        cli=("comment",),
        mcp="tasksmith_comment",
    ),
    Operation(
        name="reconcile",
        summary="Classify incomplete tasks.",
        kind="read",
        cli=("reconcile",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="tick",
        summary="Advance the pipeline.",
        kind="write",
        cli=("tick",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="section",
        summary="Assign section metadata.",
        kind="write",
        cli=("section",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="adopt",
        summary="Adopt store completion flags.",
        kind="write",
        cli=("adopt",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="finish-node",
        summary="Apply a job result to a task.",
        kind="write",
        cli=("finish-node",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="recover",
        summary="Retry a stuck AI node.",
        kind="write",
        cli=("recover",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="request-human",
        summary="Send a human request.",
        kind="write",
        cli=("request-human",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="record-human-reply",
        summary="Record a human reply.",
        kind="write",
        cli=("record-human-reply",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="metrics",
        summary="Show rolling metrics.",
        kind="read",
        cli=("metrics",),
        mcp=None,
        not_on_mcp=_OPERATOR_REASON,
    ),
    Operation(
        name="mcp",
        summary="MCP server over stdio.",
        kind="read",
        cli=("mcp",),
        mcp=None,
        not_on_mcp="starts this MCP server",
    ),
)
