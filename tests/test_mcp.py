"""MCP server over stdio. Refs: issue #8875."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

from tasksmith.body import build_controlled_notes, update_meta_field
from tasksmith.cli import main
from tasksmith.fields import FIELDS
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.sections import sections_config_from_mapping

WORKTREE = Path(__file__).resolve().parents[1]

_SECTIONS_CONFIG = {
    "version": 1,
    "sections": [
        {"id": "inbox", "name": "Inbox", "default": True},
        {"id": "docs", "name": "Docs", "keywords": ["manual"]},
    ],
}


def _patch_sections_config(monkeypatch) -> None:
    cfg, violations = sections_config_from_mapping(_SECTIONS_CONFIG)
    assert cfg is not None and not violations
    import tasksmith.cli as cli_mod

    real = cli_mod._maybe_install_from_args

    def _with_sections(args, *, sections=None):
        return real(args, sections=sections or cfg)

    monkeypatch.setattr(cli_mod, "_maybe_install_from_args", _with_sections)


def _mcp_exchange(
    root: Path,
    monkeypatch,
    lines: list[dict],
    *,
    with_sections: bool = False,
) -> list[dict]:
    if with_sections:
        _patch_sections_config(monkeypatch)
    stdin = io.StringIO(
        "".join(json.dumps(req, ensure_ascii=False) + "\n" for req in lines)
    )
    stdout = io.StringIO()
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stdout", stdout)
    code = main(["--root", str(root), "mcp"])
    assert code == 0
    out_lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    return [json.loads(ln) for ln in out_lines]


def _tool_call(method_id: int, name: str, arguments: dict) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": method_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _snapshot_root(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    out: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if path.is_file():
            out[str(path.relative_to(root))] = path.read_bytes()
    return out


def test_initialize_and_tools_list_returns_only_user_tools(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8875 AC1."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ],
    )
    assert len(responses) == 2
    init = responses[0]["result"]
    assert init["protocolVersion"] == "2025-06-18"
    assert init["serverInfo"]["name"] == "tasksmith"
    names = {tool["name"] for tool in responses[1]["result"]["tools"]}
    assert names
    assert "tasksmith_list" in names


def test_input_schema_is_built_from_fields_table(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8875 AC2."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
    )
    tools = {t["name"]: t for t in responses[0]["result"]["tools"]}
    create_props = tools["tasksmith_create"]["inputSchema"]["properties"]["items"][
        "items"
    ]["properties"]
    expected_create = {f.name for f in FIELDS if f.on_create} - {"name"} | {
        "text",
        "source_id",
        "register",
        "reason",
    }
    assert set(create_props) == expected_create
    update_props = tools["tasksmith_update"]["inputSchema"]["properties"]["changes"][
        "properties"
    ]
    expected_update = {f.name for f in FIELDS if f.on_update}
    assert set(update_props) == expected_update
    owner_field = next(f for f in FIELDS if f.name == "owner")
    assert create_props["owner"]["enum"] == list(owner_field.choices)
    assert "pattern" in create_props["due_on"]


def test_create_list_update_show_done_round_trip(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8875 AC3."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    tag = "ac3"
    create_resp = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_create",
                {
                    "items": [
                        {"text": "one", "owner": "HUMAN"},
                        {"text": "two", "owner": "HUMAN"},
                    ],
                    "tags": [tag],
                },
            )
        ],
    )[0]
    assert create_resp["result"]["isError"] is False
    created = json.loads(create_resp["result"]["content"][0]["text"])["created"]
    assert len(created) == 2

    list_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(2, "tasksmith_list", {"status": "all"})],
    )[0]
    assert list_resp["result"]["isError"] is False
    rows = json.loads(list_resp["result"]["content"][0]["text"])
    assert len(rows) == 2

    gid_one = created[0]["gid"]
    update_resp = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                3,
                "tasksmith_update",
                {"gid": gid_one, "changes": {"due_on": "2030-01-02"}},
            )
        ],
    )[0]
    assert update_resp["result"]["isError"] is False

    show_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(4, "tasksmith_show", {"gid": gid_one})],
    )[0]
    show_data = json.loads(show_resp["result"]["content"][0]["text"])
    assert show_data["due_on"] == "2030-01-02"

    done_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(5, "tasksmith_done", {"gid": gid_one})],
    )[0]
    assert done_resp["result"]["isError"] is False

    show_after = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(6, "tasksmith_show", {"gid": gid_one})],
    )[0]
    after_data = json.loads(show_after["result"]["content"][0]["text"])
    assert after_data["state"] == "DONE"


def test_missing_gid_returns_not_found_and_server_keeps_serving(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8875 AC4."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    missing = "missing-gid"
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(1, "tasksmith_show", {"gid": missing}),
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ],
    )
    show = responses[0]
    assert show["result"]["isError"] is True
    err = json.loads(show["result"]["content"][0]["text"])["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["details"]["gid"] == missing
    assert responses[1]["result"] == {}


def test_dry_run_tools_do_not_write_store(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8875 AC5."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    tag = "dry"
    seeded = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                0,
                "tasksmith_create",
                {
                    "items": [{"text": "seed", "owner": "HUMAN"}],
                    "tags": [tag],
                },
            )
        ],
    )[0]
    gid = json.loads(seeded["result"]["content"][0]["text"])["created"][0]["gid"]
    before = _snapshot_root(root)
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_create",
                {
                    "dry_run": True,
                    "items": [{"text": "solo", "owner": "HUMAN"}],
                    "tags": [tag],
                },
            ),
            _tool_call(
                2,
                "tasksmith_update",
                {
                    "dry_run": True,
                    "gid": gid,
                    "changes": {"due_on": "2030-01-01"},
                },
            ),
            _tool_call(3, "tasksmith_done", {"dry_run": True, "gid": gid}),
            _tool_call(
                4,
                "tasksmith_comment",
                {"dry_run": True, "gid": gid, "text": "hi"},
            ),
        ],
    )
    assert _snapshot_root(root) == before
    for resp in responses:
        assert resp["result"]["isError"] is False
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body.get("dry_run") is True


def test_tool_annotations_mark_read_only_and_destructive(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8875 AC6."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
    )
    tools = {t["name"]: t["annotations"] for t in responses[0]["result"]["tools"]}
    for name in (
        "tasksmith_list",
        "tasksmith_show",
        "tasksmith_tags",
        "tasksmith_fields",
        "tasksmith_intake_seen",
    ):
        assert tools[name]["readOnlyHint"] is True
    for name in (
        "tasksmith_create",
        "tasksmith_update",
        "tasksmith_external_add",
        "tasksmith_done",
        "tasksmith_cancel",
        "tasksmith_reopen",
        "tasksmith_comment",
        "tasksmith_approve",
    ):
        assert tools[name]["readOnlyHint"] is False
    assert tools["tasksmith_done"]["destructiveHint"] is True
    assert tools["tasksmith_cancel"]["destructiveHint"] is True
    assert tools["tasksmith_approve"]["destructiveHint"] is True
    for name in (
        "tasksmith_create",
        "tasksmith_update",
        "tasksmith_external_add",
        "tasksmith_reopen",
        "tasksmith_comment",
    ):
        assert tools[name]["destructiveHint"] is False


def test_intake_seen_tool_matches_cli(tmp_path: Path, monkeypatch) -> None:
    """Refs: #10286 AC8."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    ledger = root / ".tasks" / "state" / "intake-seen.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        json.dumps(
            {
                "source_id": "src-1",
                "outcome": "not_registered",
                "task_gid": None,
                "at": "2026-01-01T00:00:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    list_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_intake_seen", {"unseen": ["src-1", "src-9"]})],
    )[0]
    assert list_resp["result"]["isError"] is False
    list_body = json.loads(list_resp["result"]["content"][0]["text"])
    cli_list = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake-seen",
            "--unseen",
            "src-1",
            "--unseen",
            "src-9",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(WORKTREE / "src")},
        cwd=WORKTREE,
    )
    assert cli_list.returncode == 0, cli_list.stderr
    assert list_body == json.loads(cli_list.stdout)
    count_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(2, "tasksmith_intake_seen", {})],
    )[0]
    count_body = json.loads(count_resp["result"]["content"][0]["text"])
    cli_count = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake-seen",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(WORKTREE / "src")},
        cwd=WORKTREE,
    )
    assert cli_count.returncode == 0, cli_count.stderr
    assert count_body == json.loads(cli_count.stdout)


def test_external_add_tool_matches_cli(tmp_path: Path, monkeypatch) -> None:
    """Refs: #10286 AC9."""
    from tasksmith.local import LocalTaskStore
    from tasksmith.ops import show
    from tasksmith.runtime import set_task_store

    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    dep = store.create_task(
        "dep",
        body=build_controlled_notes(
            objective="dep",
            owner=OwnerType.HUMAN,
            state=PipelineState.READY,
            flow="personal",
        ),
    )
    at = "2026-12-20T10:00"
    title = "ext task"
    args = {
        "title": title,
        "check": "time",
        "at": at,
        "depends_on": [dep],
        "tags": ["ext-tag"],
    }
    mcp_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_external_add", args)],
        with_sections=True,
    )[0]
    assert mcp_resp["result"]["isError"] is False
    mcp_gid = json.loads(mcp_resp["result"]["content"][0]["text"])["gid"]
    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "external",
            "add",
            "--title",
            title,
            "--check",
            "time",
            "--at",
            at,
            "--depends-on",
            dep,
            "--tag",
            "ext-tag",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(WORKTREE / "src")},
        cwd=WORKTREE,
    )
    assert cli_proc.returncode == 0, cli_proc.stderr
    cli_gid = json.loads(cli_proc.stdout)["gid"]
    set_task_store(store)
    mcp_view = show(mcp_gid)
    cli_view = show(cli_gid)
    assert mcp_view["name"] == cli_view["name"] == title
    assert mcp_view["tags"] == cli_view["tags"]
    assert mcp_view.get("body") == cli_view.get("body")
    assert mcp_view["depends_on"] == cli_view["depends_on"]


def test_external_add_tool_rejects_both_at_and_in(tmp_path: Path, monkeypatch) -> None:
    """Refs: #10286 AC10."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    before = _snapshot_root(root)
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_external_add",
                {
                    "title": "x",
                    "check": "time",
                    "at": "2026-12-20T10:00",
                    "in_minutes": 5,
                },
            )
        ],
        with_sections=True,
    )[0]
    assert resp["result"]["isError"] is True
    body = json.loads(resp["result"]["content"][0]["text"])
    assert body["error"]["code"] == "CLI_USAGE"
    assert _snapshot_root(root) == before


def test_tasksmith_list_overdue_returns_past_due_only(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8928 AC7."""
    from datetime import datetime, timezone

    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gids = {}
    for name, due in [
        ("dec01", "2026-12-01"),
        ("dec05", "2026-12-05"),
        ("dec06", "2026-12-06"),
        ("nodue", None),
    ]:
        gids[name] = store.create_task(name, body=body, due_on=due)
    done_gid = store.create_task("done-dec01", body=body, due_on="2026-12-01")
    store.update_task(done_gid, completed=True)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
            if tz is None:
                return base
            return base.astimezone(tz)

    monkeypatch.setattr("tasksmith.settings.datetime", _FixedDatetime)

    list_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_list", {"overdue": True})],
    )[0]
    assert list_resp["result"]["isError"] is False
    rows = json.loads(list_resp["result"]["content"][0]["text"])
    assert {r["gid"] for r in rows} == {gids["dec01"], gids["dec05"]}


def test_invalid_json_line_returns_parse_error_and_server_keeps_serving(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8875 AC7."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    stdin = io.StringIO(
        "not-json\n"
        + json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "nope"},
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}, ensure_ascii=False)
        + "\n"
    )
    stdout = io.StringIO()
    monkeypatch.setattr("sys.stdin", stdin)
    monkeypatch.setattr("sys.stdout", stdout)
    assert main(["--root", str(root), "mcp"]) == 0
    responses = [json.loads(ln) for ln in stdout.getvalue().splitlines() if ln.strip()]
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["error"]["code"] == -32601
    assert responses[2]["error"]["code"] == -32602
    assert responses[3]["result"] == {}


def test_initialize_returns_instructions(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8911 AC1."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
        ],
    )
    init = responses[0]["result"]
    assert init["serverInfo"]["name"] == "tasksmith"
    assert isinstance(init.get("instructions"), str)
    assert init["instructions"].strip()


def test_create_returns_created_rows_and_note(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8911 AC2."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    tag = "ac2"
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_create",
                {
                    "items": [{"text": "ship it", "owner": "HUMAN"}],
                    "tags": [tag],
                },
            )
        ],
    )[0]
    body = json.loads(resp["result"]["content"][0]["text"])
    row = body["created"][0]
    assert row["gid"]
    assert row["name"] == "ship it"
    assert row["state"] == "REVIEW"
    assert row["permalink_url"]
    assert body["note"] == (
        "New tasks start in REVIEW; an AI task with no design violations and no judgments "
        "moves to READY on the next tick, anything else waits for a human."
    )


def test_create_without_created_has_no_note(tmp_path: Path, monkeypatch) -> None:
    """Refs: #8911 AC3."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_create",
                {
                    "items": [{"text": "bad", "owner": "NOPE"}],
                    "tags": ["t"],
                },
            )
        ],
    )[0]
    body = json.loads(resp["result"]["content"][0]["text"])
    assert body["created"] == []
    assert "note" not in body


def test_update_dry_run_returns_changed_without_write(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #8911 AC6."""
    from tasksmith.body import build_controlled_notes

    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gid = store.create_task("due", body=body, due_on="2026-12-04")
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_update",
                {
                    "dry_run": True,
                    "gid": gid,
                    "changes": {"due_on": "2026-12-10"},
                },
            ),
            _tool_call(2, "tasksmith_show", {"gid": gid}),
        ],
    )
    update_body = json.loads(responses[0]["result"]["content"][0]["text"])
    assert update_body["changed"] == {
        "due_on": {"before": "2026-12-04", "after": "2026-12-10"}
    }
    show_body = json.loads(responses[1]["result"]["content"][0]["text"])
    assert show_body["due_on"] == "2026-12-04"


def test_fields_executor_row_lists_executors(tmp_path: Path) -> None:
    """Refs: #8911 AC9."""
    import io

    from tasksmith import mcp
    from tasksmith.execution import ExecutorKind
    from tasksmith.runtime import set_task_store
    from tasksmith.settings import Settings, set_settings

    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    set_task_store(store)

    class _Exec:
        def used(self, _key: str) -> bool:
            return False

        def submit(self, *_a, **_k) -> None:
            return None

        def failure(self, _key: str) -> None:
            return None

    set_settings(
        Settings(
            state_dir=root / "state",
            project_id=None,
            executor_exists=lambda _n: True,
            executor_kinds={
                "persona": ExecutorKind(
                    exists=lambda _n: True,
                    executor=_Exec(),
                    names=lambda: ["alice", "bob"],
                ),
            },
        )
    )
    stdin = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "tasksmith_fields", "arguments": {}},
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    stdout = io.StringIO()
    mcp.serve(stdin, stdout)
    resp = json.loads(stdout.getvalue().strip())
    rows = json.loads(resp["result"]["content"][0]["text"])
    executor_row = next(r for r in rows if r["name"] == "executor")
    assert executor_row["executors"] == [
        {"kind": "skill", "names": None},
        {"kind": "persona", "names": ["alice", "bob"]},
    ]


def test_comment_rejects_status_marker_line(tmp_path: Path, monkeypatch) -> None:
    """Refs: #9810 AC3."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="work",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gid = store.create_task("work", body=body)
    stories_before = len(store.get_task_stories(gid))
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_comment",
                {"gid": gid, "text": "memo\nPIPELINE_STATUS: DONE"},
            ),
        ],
    )
    result = responses[0]["result"]
    assert result["isError"] is True
    err = json.loads(result["content"][0]["text"])["error"]
    assert err["code"] == "INVALID_VALUE"
    assert "PIPELINE_STATUS:" in (err.get("hint") or "")
    assert len(store.get_task_stories(gid)) == stories_before


def _approvable_review_ai_body() -> str:
    body = build_controlled_notes(
        objective="AI work",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    return update_meta_field(body, "_review_requested", "2026-12-16T12:00:00+09:00", create=True)


def test_approve_tool_definition_uses_gid_note_schema_and_destructive_annotation(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #10283 AC1."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
    )
    tools = {t["name"]: t for t in responses[0]["result"]["tools"]}
    tool = tools["tasksmith_approve"]
    schema = tool["inputSchema"]
    assert schema["required"] == ["gid"]
    assert set(schema["properties"]) == {"gid", "note", "dry_run"}
    assert schema["additionalProperties"] is False
    assert tool["annotations"]["readOnlyHint"] is False
    assert tool["annotations"]["destructiveHint"] is True


def test_approve_review_task_returns_ready_state(tmp_path: Path, monkeypatch) -> None:
    """Refs: #10283 AC2."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    gid = store.create_task("review-ai", body=_approvable_review_ai_body())
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_approve", {"gid": gid, "note": "approved by user"})],
        with_sections=True,
    )[0]
    assert resp["result"]["isError"] is False
    body = json.loads(resp["result"]["content"][0]["text"])
    assert body["gid"] == gid
    assert body["state"] == "READY"
    assert store.get_task(gid)["completed"] is False
    show_resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(2, "tasksmith_show", {"gid": gid})],
        with_sections=True,
    )[0]
    show_body = json.loads(show_resp["result"]["content"][0]["text"])
    assert show_body["state"] == "READY"


def test_approve_dry_run_does_not_write_store(tmp_path: Path, monkeypatch) -> None:
    """Refs: #10283 AC3."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    gid = store.create_task("review-ai", body=_approvable_review_ai_body())
    stories_before = len(store.get_task_stories(gid))
    before = _snapshot_root(root)
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_approve", {"gid": gid, "dry_run": True})],
        with_sections=True,
    )[0]
    assert resp["result"]["isError"] is False
    body = json.loads(resp["result"]["content"][0]["text"])
    assert body == {"dry_run": True, "gid": gid, "command": "approve"}
    assert _snapshot_root(root) == before
    assert len(store.get_task_stories(gid)) == stories_before
    show_body = json.loads(
        _mcp_exchange(
            root,
            monkeypatch,
            [_tool_call(2, "tasksmith_show", {"gid": gid})],
            with_sections=True,
        )[0]["result"]["content"][0]["text"]
    )
    assert show_body["state"] == "REVIEW"


def test_approve_invalid_state_returns_error_without_writing(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #10283 AC4."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="finished",
        owner=OwnerType.HUMAN,
        state=PipelineState.DONE,
        flow="personal",
    )
    gid = store.create_task("done-task", body=body)
    stories_before = len(store.get_task_stories(gid))
    before = _snapshot_root(root)
    resp = _mcp_exchange(
        root,
        monkeypatch,
        [_tool_call(1, "tasksmith_approve", {"gid": gid})],
    )[0]
    assert resp["result"]["isError"] is True
    err = json.loads(resp["result"]["content"][0]["text"])["error"]
    assert err["code"] == "INVALID_STATE"
    assert err["details"]["gid"] == gid
    assert _snapshot_root(root) == before
    assert len(store.get_task_stories(gid)) == stories_before


def test_initialize_instructions_require_human_request_for_approval(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #10283 AC5."""
    root = tmp_path / "mcp-root"
    root.mkdir()
    responses = _mcp_exchange(
        root,
        monkeypatch,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
        ],
    )
    instructions = responses[0]["result"]["instructions"]
    lowered = instructions.lower()
    assert "approve" in lowered
    assert "asked" in lowered


def _run_add_cli(root: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    return subprocess.run(
        [sys.executable, "-m", "tasksmith", "--root", str(root), "add", *argv],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )


def _comparable_task(task: dict) -> dict:
    return {
        "name": task["name"],
        "body": task["body"],
        "due_on": task.get("due_on"),
        "section_gid": task.get("section_gid"),
    }


def test_add_and_mcp_create_store_equivalent_fields(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #10285 AC6."""
    from tasksmith.language import set_language

    set_language(None)
    root_cli = tmp_path / "cli-root"
    root_mcp = tmp_path / "mcp-root"
    root_cli.mkdir()
    root_mcp.mkdir()
    tag = "eq"
    reference = "source: notes"
    name = "same fields"
    acceptance = "- [ ] ship"

    add_proc = _run_add_cli(
        root_cli,
        "--name",
        name,
        "--tag",
        tag,
        "--reference",
        reference,
        "--set",
        "owner=HUMAN",
        "--due",
        "2026-12-20",
        "--set",
        f"acceptance={acceptance}",
    )
    assert add_proc.returncode == 0, add_proc.stderr

    mcp_resp = _mcp_exchange(
        root_mcp,
        monkeypatch,
        [
            _tool_call(
                1,
                "tasksmith_create",
                {
                    "items": [
                        {
                            "text": name,
                            "owner": "HUMAN",
                            "due_on": "2026-12-20",
                            "acceptance": acceptance,
                        }
                    ],
                    "tags": [tag],
                    "reference": reference,
                },
            )
        ],
    )[0]
    assert mcp_resp["result"]["isError"] is False

    cli_task = LocalTaskStore(root_cli).list_tasks(None)[0]
    mcp_gid = json.loads(mcp_resp["result"]["content"][0]["text"])["created"][0]["gid"]
    mcp_task = LocalTaskStore(root_mcp).get_task(mcp_gid)
    assert _comparable_task(cli_task) == _comparable_task(mcp_task)


def test_add_keeps_intake_and_mcp_payload_contracts(
    tmp_path: Path, monkeypatch
) -> None:
    """Refs: #10285 AC7."""
    root = tmp_path / "payload-root"
    root.mkdir()
    items = tmp_path / "one.json"
    items.write_text(json.dumps([{"text": "solo", "owner": "HUMAN"}]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")

    intake_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake",
            "--items",
            str(items),
            "--tag",
            "t",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake_proc.returncode == 0, intake_proc.stderr
    intake_payload = json.loads(intake_proc.stdout)
    assert set(intake_payload.keys()) == {"created", "skipped", "failed", "note"}
    intake_row = intake_payload["created"][0]
    assert set(intake_row.keys()) == {"gid", "name", "state", "permalink_url"}

    mcp_root = tmp_path / "mcp-payload"
    mcp_root.mkdir()
    mcp_resp = _mcp_exchange(
        mcp_root,
        monkeypatch,
        [
            _tool_call(
                2,
                "tasksmith_create",
                {"items": [{"text": "solo2", "owner": "HUMAN"}], "tags": ["t"]},
            )
        ],
    )[0]
    assert mcp_resp["result"]["isError"] is False
    mcp_payload = json.loads(mcp_resp["result"]["content"][0]["text"])
    assert set(mcp_payload.keys()) == {"created", "skipped", "failed", "note"}
    mcp_row = mcp_payload["created"][0]
    assert set(mcp_row.keys()) == {"gid", "name", "state", "permalink_url"}
