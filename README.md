# tasksmith

![version](https://img.shields.io/github/v/tag/sumipan/tasksmith)

tasksmith is a coordinator that moves work forward when humans and AI agents are nodes in the same task DAG. The task body in the fixed `tasksmith/v1` format is the source of truth. State transitions are deterministic (`tick` decides what runs next).

tasksmith is not a scheduler or job runner, not an LLM client, and not a hosted service. AI nodes are handed off to ghdag through an `Executor`, and human nodes go through a `HumanChannel` that asks and waits for a reply.

To report a security vulnerability, see [SECURITY.md](SECURITY.md).

## Install

```bash
git clone https://github.com/sumipan/tasksmith.git
cd tasksmith
git checkout <tag>   # optional: pin a release
pip install "ghdag @ git+https://github.com/sumipan/ghdag.git@main"
pip install -e ".[dev]"
```

Python `>=3.14`. The only runtime dependency is `ghdag>=0.168.0`. `pyproject.toml` declares only that lower bound and no source, so install ghdag first. There is no console script; run the CLI as `python -m tasksmith`.

## Quick start

This walkthrough needs no ghdag runner and no LLM. Run the commands in order from an empty working directory; each `--root` is the `demo` directory.

```bash
mkdir demo
python -m tasksmith --root demo add --name "Draft the agenda" --tag weekly --set objective="Write the agenda" --set acceptance="Agenda shared"
python -m tasksmith --root demo list
python -m tasksmith --root demo update 1 --due 2027-01-08
python -m tasksmith --root demo done 1
```

```
created gid=1 state=REVIEW
1 REVIEW 'Draft the agenda'
1 REVIEW 'Draft the agenda'
1 DONE
```

An EXTERNAL node waits on an outside condition; the built-in `time` probe completes it and announces its `text`.

```bash
python -m tasksmith --root demo external add --title "wait demo" --check time --in 0 --param text=hello
python -m tasksmith --root demo --route claude tick
cat demo/.tasks/announcements.md
python -m tasksmith --root demo reconcile
```

```
4
external gid=4 done
hello
ready=0 review=0 waiting_human=0 blocked=0 drift=0
```

AI nodes (ghdag `Executor`) and human nodes (`HumanChannel`) are described in [Concepts](#concepts) and [Extending](#extending).


## Concepts

**Pipeline states** (`model.PipelineState`): `READY`, `RUNNING`, `WAITING_HUMAN`, `REVIEW`, `DONE`, `BLOCKED`, `CANCELLED`. (`NORMALIZED` is a normalize-step marker, not a state-machine state.)

**Owners** (`model.OwnerType`): `HUMAN`, `AI`, `EXTERNAL`.

**Flows** (`model.FLOW_DAG`, `model.FLOW_PERSONAL`): `dag` nodes form the dependency graph that `tick` drives; `personal` nodes only have their state synced.

**External nodes** wait on an outside condition instead of an executor or a human reply. During `tick`, tasksmith probes nodes that are `flow: dag`, `state: READY`, and `owner: EXTERNAL` once their scheduled time has passed. The keys that configure them are listed in [Control metadata](#control-metadata).

- **Built-in probes** (`external.BUILTIN_PROBES`): `time` marks the node `DONE` when due and uses its text parameter as the announcement body. `file_exists` completes when its path parameter exists (`~` is expanded).
- **Host probes**: `Settings(probes={"name": probe})` where `probe(task: dict, params: dict[str, str]) -> ProbeResult`. `ProbeResult.status` is a `ProbeStatus` (strings `done`, `continue`, `speak` are accepted): `done` (complete), `continue` (poll again), or `speak` (announce `report`, then poll again); other values raise `ValueError` at construction. `ProbeResult.notify` (default `True`) controls whether tasksmith sends the report through the human channel. A built-in probe name in `Settings.probes` raises `InvalidSettingsError`, and `external.resolve_probe` always resolves built-in probes first.
- **Scheduling**: Outside the check window, the next check moves to the next window opening. During `Settings.quiet_hours`, probes are skipped unless the node opts in. Each `tick` runs at most `--max-external` nodes (default 3). Non-`done` outcomes and probe errors count as one check; when the count reaches the maximum, the node becomes `BLOCKED`. Invalid external settings or unknown probe names are sent to `REVIEW` by the design gate on `tick`.
- **Notifications**: With a report target, `HumanChannel.follow_up`; otherwise `HumanChannel.announce(text)` (the bundled `FileChannel` appends to `.tasks/announcements.md`). The completion and exhaustion texts come from `language_en`.

**Body shape**: eight sections, with headings from the bundled English pack (`language_en`): `Objective`, `Deliverables`, `Procedure and constraints`, `Acceptance criteria`, `Open decisions`, `Working draft`, `References`, `Control metadata`. The `Control metadata` section holds `- key: value` lines (see [Control metadata](#control-metadata)); keys that start with `_` are internal and written by tasksmith. Humans may edit only `Working draft` and `Acceptance criteria`.

**Dependencies**: a node is not ready until every task id listed in `depends_on` is `DONE`.

**Tags** (`tasksmith.tags`): comma-separated names (`tasksmith.tags.parse_tags` / `set_tags`) that group tasks that came from the same meeting or request. Sections differ from tags: sections are a small set of host-defined lanes with one section per task; tags grow at registration time and a task may carry several. A tag group is **finished** when `tasksmith.tags.summarize` finds at least one completed task and zero incomplete ones among parentless tasks and their direct children sharing that tag; `finished_at` is the maximum `completed_at` among completed tasks in the group.

## Control metadata

Keys in the **Control metadata** section that the core reads (from `src/tasksmith/`). This table is the only place that explains external node keys.

| Key | Who sets | Meaning |
|-----|----------|---------|
| `format` | Core / templates | `tasksmith/v1` marker |
| `state` | Core / operators | Pipeline state |
| `owner` | Core / operators | `HUMAN` / `AI` / `EXTERNAL` |
| `flow` | Core | `dag` or `personal` |
| `executor` | Operators | `<kind>:<name>` when `owner: AI` |
| `depends_on` | Operators | Comma-separated task ids |
| `inputs` / `outputs` | Operators | Opaque labels (finish_node digest) |
| `tags` | Operators | Comma-separated tag names |
| `section` | Operators / assign_sections | Section id |
| `start_on` | Operators | `YYYY-MM-DD` earliest start date; tick holds AI nodes until this date in `Settings.timezone` |
| `not_before` | Operators (`update --set`) | `YYYY-MM-DDTHH:MM`, optional offset; tick holds the node until then |
| `location` | Operators | Parent location hint for reconcile |
| `check` | EXTERNAL setup | Probe name: a built-in probe or a name in `Settings.probes` |
| `check_at` | EXTERNAL setup | `YYYY-MM-DDTHH:MM` time of the next probe; without an offset it uses `Settings.timezone` |
| `check_every` / `check_max` | EXTERNAL setup | Required positive integers (`external add` defaults: 60 and 5); `check_every` is the retry interval and `check_max` the attempt limit before `BLOCKED` |
| `check_window` | EXTERNAL setup | Optional `HH:MM-HH:MM` window for probes; midnight wrap allowed |
| `check_params` | EXTERNAL setup | Optional JSON object of strings passed to the probe |
| `report_to` | EXTERNAL setup | Optional target for `HumanChannel.follow_up` |
| `check_in_quiet` | EXTERNAL setup | Optional; `yes` allows probes during `quiet_hours` |
| `_checks` | Core | External probe attempt count |
| `_remind` | Operators | `off` disables reminders |
| `_waiting_since` | Core | ISO timestamp when human wait started |
| `_reminded_count` | Core | Human reminder count |
| `_request_id` | Core | Human channel request ref |
| `_andon_id` | Host / human channel | Andon ref; an error is raised if it is set without `_request_id` |
| `_review_requested` | Core | Review digest timestamp |
| `_replan_count` | Core | Human replan generation |
| `_section_unresolved` | Core | Section assignment failure marker |

## Configuration

Settings come from one of two sources, and the later `set_settings` call replaces the earlier one. With `--root`, the CLI builds a `Settings` from its flags (`--timezone`, `--sections-file`) plus the `Settings` field defaults and installs it with `set_settings`, replacing any `Settings` installed before; the exception is `fields`, which keeps `Settings` that are already installed. A library host calls `set_settings(Settings(...))` itself, and every field it does not pass takes the dataclass default. `--timezone` and `--sections-file` without `--root` exit with a usage error, and the CLI exits `2` if `TASKSMITH_ROOT` is set.

### Settings

`Settings` is a frozen dataclass; pass keyword arguments only (`tasksmith.settings.set_settings`).

| Field | Required | Default | Use |
|-------|----------|---------|-----|
| `state_dir` | yes | — | Directory for `pending.json`, `metrics.jsonl`, `digest.json`, `intake-seen.jsonl` |
| `project_id` | yes | — | Default project id (may be `None` locally) |
| `executor_exists` | yes | — | Callable checking executor name availability |
| `executor_kinds` | no | `{}` | Map kind name → `ExecutorKind` |
| `request_channel_id` | no | `None` | Channel id for human requests |
| `timezone` | no | `"UTC"` | IANA zone for local timestamps and external scheduling; a `str` that `zoneinfo.ZoneInfo` loads |
| `sections` | no | `None` | `SectionsConfig` for `assign_sections` |
| `remind_after_hours` | no | `24` | First human reminder threshold; `int` >= 1 |
| `remind_max_count` | no | `3` | Max reminders per wait; `int` >= 0 |
| `review_daily_cap` | no | `3` | Cap review digest entries per day; `int` >= 0 |
| `quiet_hours` | no | `None` | `(start, end)` `HH:MM` pair in `timezone`; `None` or a tuple / list of exactly two `HH:MM` strings |
| `digest_at` | no | `None` | Review digest schedule hint; `None` or one `HH:MM` string |
| `probes` | no | `{}` | Custom external probes |

A value of the wrong shape (including a `bool` for the integer fields, `skill` in `executor_kinds` or a built-in name in `probes`) raises `tasksmith.settings.InvalidSettingsError` when `Settings` is constructed.

### Time and timezones

| Input | Zone |
|-------|------|
| `external add --at` without offset | `Settings.timezone` |
| Scheduled probe time stored on EXTERNAL bodies | `Settings.timezone` (formatted without offset) |
| `Settings.quiet_hours` | `Settings.timezone` |
| `tags --finished-since` / `--finished-until` without offset | UTC |
| `completed_at` on tasks | UTC |
| `intake-seen.jsonl` `at` field | UTC (timezone-aware) |
| `due_on` / `start_on` | Calendar dates (`YYYY-MM-DD`), not clock time; tick compares `start_on` with the current date in `Settings.timezone` |

### On-disk layout

Under `<root>/.tasks/`:

| Path | Content |
|------|---------|
| `tasks/<id>.json` | One task (`gid`, `name`, `body`, `completed`, `completed_at`, `due_on`, `project`, `section`, `parent`, `assignee`, `created_at`, `modified_at`, …) |
| `tasks/<id>.stories.jsonl` | Append-only comment/system stories |
| `counter` | Last allocated numeric id |
| `lock` | Advisory `flock` lock file (stays on disk; kernel releases the lock when the holder exits) |
| `requests/<n>.md` | Human request text |
| `announcements.md` | Channel announcements |
| `channel.lock` | Advisory `flock` for channel writers (file stays on disk) |
| `state/pending.json` | Pending human interactions |
| `state/metrics.jsonl` | Metrics events |
| `state/digest.json` | Review digest cursor state |
| `state/intake-seen.jsonl` | Intake source_id ledger (UTC `at` per line) |
| `state/intake-seen.jsonl.lock` | Advisory `flock` while appending intake-seen records (file stays on disk) |
| `state/pending.json.lock` | Advisory `flock` taken while `pending.json` is updated (file stays on disk) |

CLI commands with `--route` also use `<root>/jobs/` (ghdag queue; override with `--queue-dir`) and `<root>/.pipeline-state/`.

Ids are decimal strings allocated from `counter` under an exclusive `flock` lock so multiple processes can share one root safely.

## CLI

```
python -m tasksmith [--root DIR] [--queue-dir DIR] [--route ENGINE[:MODEL]]... [--timezone TZ] COMMAND ...
```

Global options (before the command):

| Flag | Meaning |
|------|---------|
| `--root` | Local store root |
| `--queue-dir` | Ghdag queue directory (default `<root>/jobs` when `--root` is set) |
| `--route` | Engine[:model] route (repeatable). Required for `tick` and `record-human-reply` when using `--root` without a host-injected executor/thinker |
| `--timezone` | IANA timezone for `Settings.timezone` when using `--root` (default `UTC`) |

`--timezone` and per-command `--sections-file` require `--root`. Most store-mutating commands exit `2` when `--root` is missing.

### fields

List task field definitions (`tasksmith.fields.FIELDS`). One text line per field, or with `--json` an array of objects with keys `name`, `kind`, `choices` (only when `kind` is `choice`), `on_create`, `on_update`, and `description` (`tasksmith.frontend.field_rows`).

Writes: no. `--root` is not required (`main` handles `fields` before store setup).

Exit: `0`.

### JSON task ids

`reconcile --json` lists nodes with `gid`. `show` and `list --json` also use `gid` (`ops.py`).

### reconcile

Classify incomplete tasks.

| Flag | Notes |
|------|-------|
| `--project` | Project filter |
| `--json` | Reconcile buckets as JSON (lists of nodes; bodies stripped) |

Writes: no. Exit: `0`. Text line: `ready=… review=… waiting_human=… blocked=… drift=…` plus `ready:` lines.

### tick

Advance the pipeline (AI runs, human requests, external probes, section assign, adopt, rollup, review transitions).

`READY` tasks that fail `check_design_doc` go to `REVIEW` with the violations as a comment; this includes `design_doc.judgment_in_objective` (an `### Open decisions` block inside the objective).

| Flag | Default | Notes |
|------|---------|-------|
| `--project` | — | Project filter |
| `--json` | off | `status`, `task_gid`, `name`, `message`, `request_text`, `reminded_gids`, `counts`, `warnings`, optional `dry_run` |
| `--dry-run` | off | No writes |
| `--max` | `1` when unset | Max concurrent AI runs (>=1) |
| `--max-human` | `3` | Max human requests per tick |
| `--max-review` | `1` | Max review transitions |
| `--max-rollup` | `5` | Max rollup actions |
| `--max-adopt` | `10` | Max adoption actions inside tick |
| `--max-section` | `5` | Max section assignments per tick |
| `--max-external` | `3` | Max external probes per tick |
| `--sections-file` | — | Section rules JSON (with `--root`, merged into Settings) |

Writes: yes (unless `--dry-run`). Exit: `0`, or `2` when `--route` is required but missing.

### section

Assign section metadata from `Settings.sections` / `--sections-file`.

| Flag | Default | Notes |
|------|---------|-------|
| `--project`, `--json`, `--dry-run` | | |
| `--max-section` | `200` | Max assignments (>=0) |
| `--sections-file` | — | Required with `--root` when sections are not pre-installed |

Writes: yes (unless `--dry-run`). Exit: `0`, or `2` when sections file missing with `--root`.

### adopt

Adopt store completion flags into pipeline state.

| Flag | Default |
|------|---------|
| `--max-adopt` | `10` |
| `--project`, `--json`, `--dry-run` | |

Writes: yes (unless `--dry-run`). Exit: `0`, or `1` when adoption errors occur.

### finish-node

Apply a ghdag job result file to a task.

Positional: `task_gid`. Requires `--result` and `--meta-digest`. Optional `--json`, `--dry-run`. Writes: yes (unless `--dry-run`). Exit: `0`.

### recover

Retry a stuck AI node. Positional: `task_gid`. Optional `--project`, `--json`, `--dry-run`. Writes: yes (unless `--dry-run`). Exit: `0` when recovered, `1` otherwise. When the task cannot be recovered, stderr gets `error[INVALID_STATE]: <message>` and a hint line, and with `--json` stdout still gets the result object (`status`, `task_gid`, `message`), not the `{"error": ...}` object.

### request-human

Send a human request for a task. Positional: `task_gid`. Optional `--project`, `--json`, `--dry-run`. Writes: yes (unless `--dry-run`). Exit: `0`.

### record-human-reply

Record and interpret a human reply. Positional: `task_gid`. Requires `--message` and `--ref`. Optional `--project`, `--json`, `--dry-run`. Needs `--route` (or host thinker). Writes: yes (unless `--dry-run`). Exit: `0`.

### metrics

Rolling metrics from `state/metrics.jsonl`.

| Flag | Default |
|------|---------|
| `--days` | `7` (>=1) |
| `--json` | off |

Writes: no. Exit: `0`.

### intake

Register tasks from a JSON array (`--items` file, repeatable `--tag`, optional `--reference`, `--project`, `--json`, `--dry-run`).

### intake-seen

Query intake seen ledger. Exit: `0`.

### tags

Summarize tasks by tag. Optional `--project`, `--json`. `--finished-since` / `--finished-until` filter finished groups by `finished_at` (timezone-less instants parsed as UTC; `--finished-until` is exclusive: groups with `finished_at >= until` are dropped). Exit: `0`, or `2` on bad instants.

### external add

Create an EXTERNAL task. Requires `--title`, `--check`, and exactly one of `--at YYYY-MM-DDTHH:MM` or `--in MINUTES`. Optional `--every` (default 60), `--check-max` (default 5), `--window`, `--param key=value` (repeatable), `--report-to`, `--depends-on`, `--tag`, `--project`, `--json`, `--dry-run`. Writes: yes (unless `--dry-run`). Exit: `0` / `2`.

### show

Show one task. Positional: `task_gid`. `--history` (default 5). `--json` emits the ops view dict. Exit: `0`, `1` when not found.

### list

List tasks with filters (`--project`, `--status`, `--owner`, `--tag`, `--due-before`, `--sort`); `--json` for JSON. Exit: `0`.

### update

Patch task fields. Positional: `task_gid`. `--set field=value` (repeatable), `--add-tag`, `--remove-tag`, `--due`, `--json`, `--dry-run`. Exit: `0` / `1` / `2`.

### done / cancel / reopen / comment

Lifecycle and comments. `done` / `cancel` accept optional `--note`. `comment` requires `--text`. All support `--json` and `--dry-run` where applicable. Exit: `0` (or `1` on store errors).

`cancel` sets the task state to `CANCELLED` and marks it completed, so it leaves the open task list. `DONE`, `RUNNING`, and `CANCELLED` tasks cannot be cancelled (`INVALID_STATE`). `reopen` moves a `DONE`, `BLOCKED`, or `CANCELLED` task back to `READY` and clears the completed mark.

### Intake items

`tasksmith.intake.register_items` and the CLI `intake` command accept a JSON array of items. Each item is a JSON object.

| Key | Role |
|-----|------|
| `text` | Required task title / objective source |
| `owner` | `HUMAN` or `AI` (default `HUMAN`) |
| `register` | `true` / `false` (default `true`) — skip creation when `false` |
| `reason` | Text recorded when `register` is `false` |
| `source_id` | Optional stable id for the intake-seen ledger |
| `name`, `due_on`, `section`, `executor`, `depends_on`, `start_on`, `tags`, `objective`, `deliverables`, `procedure`, `acceptance`, `judgments`, `references`, `parent` | Same fields as `update --set` / create (see **Operator workflows**) |

Created tasks use `state: REVIEW`; `HUMAN` gets `flow: personal`, `AI` gets `flow: dag`. All specified tags are attached; `--reference` text goes in the `References` section.

Duplicate suppression: among parentless tasks in the same project (including completed ones), if any task with the same `text` already carries one of the given tags, no new task is created. The second item with the same `text` in one call is also skipped (reason `already registered`).

CLI: `intake --items <file> [--project <id>] --tag <name> [--tag ...] [--reference <text>]`. With `--json`, stdout is `{"created", "skipped", "failed"}` (indented). Exit `0` when `failed` is empty, `1` otherwise, `2` when `--items` or any `--tag` is missing or the items file is invalid (including a file that is not UTF-8). Without `--json`, after the count line on stdout, each failed item is printed on stderr as `failed: <text> <reason>` (`(no text)` when the item has no text).

`intake-seen` reads `state/intake-seen.jsonl`. With `--unseen ID` (repeatable), stdout lists source IDs from the arguments that are not yet in the ledger. Without `--unseen`, stdout is the count of recorded source IDs (or JSON `{"count": n}`).

### Operator workflows

These commands operate on the task store without advancing the DAG (except where noted). Field keys match `tasksmith.fields.FIELDS` (`fields` is not public API).

| Goal | Command |
|------|---------|
| Register from JSON | `intake --items … --tag …` |
| Query intake ledger | `intake-seen` / `intake-seen --unseen …` |
| Inspect one task | `show <gid> [--history N]` |
| List tasks | `list [--status open|done|all] [--owner …] [--tag …] [--due-before …] [--sort due|id]` |
| Patch fields | `update <gid> --set field=value … [--add-tag …] [--remove-tag …] [--due YYYY-MM-DD]` |
| Complete / cancel / reopen | `done` / `cancel` / `reopen` |
| Comment | `comment <gid> --text …` |

## MCP server

Start with `python -m tasksmith [--root DIR] [--queue-dir DIR] [--route ENGINE[:MODEL]]... [--timezone TZ] mcp`. Global options match other commands (`--root`, and so on). The process speaks newline-delimited JSON-RPC 2.0 on stdio. Supported `protocolVersion` is `2025-06-18`. Methods: `initialize`, `ping`, `tools/list`, `tools/call`. Notifications get no response.

The only supported entry point is the CLI `mcp` subcommand. `tasksmith.mcp.__all__` lists `serve` for in-package use only; `tasksmith.mcp.serve` is not public API.

| Tool | Role | Writes store | `annotations` |
|------|------|--------------|-----------------|
| `tasksmith_list` | List tasks with filters | no | `readOnlyHint: true` |
| `tasksmith_show` | Show one task | no | `readOnlyHint: true` |
| `tasksmith_tags` | Summarize by tag | no | `readOnlyHint: true` |
| `tasksmith_fields` | Field definitions | no | `readOnlyHint: true` |
| `tasksmith_create` | Register intake items | yes | `readOnlyHint: false`, `destructiveHint: false` |
| `tasksmith_update` | Patch fields / tags | yes | `readOnlyHint: false`, `destructiveHint: false` |
| `tasksmith_comment` | Append a comment | yes | `readOnlyHint: false`, `destructiveHint: false` |
| `tasksmith_reopen` | Reopen a task | yes | `readOnlyHint: false`, `destructiveHint: false` |
| `tasksmith_done` | Mark done | yes | `readOnlyHint: false`, `destructiveHint: true` |
| `tasksmith_cancel` | Cancel | yes | `readOnlyHint: false`, `destructiveHint: true` |

Every write tool accepts `dry_run`.

`tasksmith_create` `items[]` and `tasksmith_update` `changes` schemas are built from `FIELDS` (`on_create` / `on_update`, `kind` → JSON Schema). Adding a field definition extends those tool arguments automatically.

On success, `content[0].text` always holds the payload as JSON and `isError` is `false`. `structuredContent` is set on success only when the payload is a JSON object. `tasksmith_list`, `tasksmith_tags`, `tasksmith_fields`, and `tasksmith_intake_seen` with `unseen` return a JSON array, so their success results have no `structuredContent`; clients read those results from `content[0].text`. Tool-level failures return `result.isError: true` and put the same `{"error": {...}}` object as CLI `--json` in `structuredContent`; `content[0].text` is `error[<code>]: <message>` (plus a `hint: <hint>` line when set). A `tasksmith_create` call with failed items returns `isError: true`, the full created / skipped / failed payload in `structuredContent`, and `error[INTAKE_FAILED]: <n> item(s) failed` as text. Unknown tool names or non-object `arguments` yield a JSON-RPC `error` with code `-32602`.

Example client permissions (Claude Code, server name `tasksmith`, tool ids `mcp__tasksmith__<tool>`):

- `allow` (no prompt): `tasksmith_list`, `tasksmith_show`, `tasksmith_tags`, `tasksmith_fields`, `tasksmith_create`, `tasksmith_comment`
- `ask` (confirm): `tasksmith_update`, `tasksmith_done`, `tasksmith_cancel`, `tasksmith_reopen`

Not exposed as MCP tools (use the CLI or Python API): `tick`, `reconcile`, `section`, `adopt`, `finish-node`, `recover`, `request-human`, `record-human-reply`, `intake-seen`, `external add`, `metrics`, and the rest of the coordinator surface.

## Public API

Only the modules and names below are public. Names not listed here, and any module without a listing, are not part of the stable API. Modules such as `tasksmith.local`, `tasksmith.store`, `tasksmith.pending`, `tasksmith.fields`, `tasksmith.ops`, `tasksmith.mcp`, `tasksmith.frontend`, `tasksmith.operations`, and submodules under `tasksmith.asana.*` are internal (some define `__all__` for in-package use only). A public module's `__all__` can also list names that are not in the table; those names are for in-package use only and are not public.

| Module | Names |
|--------|-------|
| `tasksmith` | `LocalTaskStore`, `TaskNotFoundError`, `TaskStore`, `TaskStoreError`, `TasksmithError`, `__version__` |
| `tasksmith.asana` | `AsanaAPIError`, `AsanaClient`, `AsanaConfigError`, `AsanaError`, `AsanaRateLimitError`, `AsanaTaskStore` |
| `tasksmith.body` | `FORMAT_MARKER`, `FORMAT_VERSION`, `build_controlled_notes`, `format_version`, `is_controlled_notes`, `new_controlled_notes`, `parse_meta_field`, `parse_sections`, `parse_start_on`, `remove_meta_field`, `replace_editable_sections`, `set_start_on`, `update_meta_field` |
| `tasksmith.cli` | `main` |
| `tasksmith.events` | `EVENT_KINDS`, `EventKind`, `EventSink`, `NullSink`, `TasksmithEvent`, `first_line`, `safe_emit`, `utc_now_iso` |
| `tasksmith.execution` | `EngineFailed`, `EngineUnavailable`, `Executor`, `ExecutorKind`, `GhdagExecutor`, `GhdagThinker`, `QuotaSetupError`, `Thinker`, `executor`, `executor_kind`, `parse_executor`, `set_executor`, `set_thinker`, `thinker` |
| `tasksmith.external` | `BUILTIN_PROBES`, `Probe`, `ProbeResult`, `ProbeStatus`, `new_external_body`, `parse_check_at`, `parse_check_params`, `resolve_probe` |
| `tasksmith.file_channel` | `FileChannel` |
| `tasksmith.gates` | `check_design_doc` |
| `tasksmith.human` | `HumanChannel`, `RequestHumanResult`, `RecordHumanReplyResult`, `request_human`, `record_human_reply` |
| `tasksmith.intake` | `IntakeInputError`, `IntakeResult`, `mark_seen`, `parse_due_on`, `register_items`, `result_payload`, `seen_ids`, `unseen`, `seen_lock` |
| `tasksmith.language` | `LanguagePack`, `SECTION_IDS`, `language`, `language_installed`, `set_language`, `validate_pack` |
| `tasksmith.language_en` | `EN` |
| `tasksmith.model` | `FLOW_DAG`, `FLOW_PERSONAL`, `FlowType`, `OwnerType`, `PipelineState`, `Violation` |
| `tasksmith.reconcile` | `ReconcileCategory`, `ReconcileNode`, `ReconcileResult`, `reconcile` |
| `tasksmith.runtime` | `NotConfiguredError`, `RemovedEnvError`, `human_channel`, `human_channel_installed`, `reject_root_env`, `set_human_channel`, `set_task_store`, `task_store` |
| `tasksmith.sections` | `ALLOWED_KEYS`, `ALLOWED_TOP_LEVEL_KEYS`, `SectionDef`, `SectionsConfig`, `classify_section`, `sections_config_from_mapping` |
| `tasksmith.settings` | `InvalidSettingsError`, `Settings`, `local_today`, `local_tz`, `parse_hhmm`, `set_settings`, `settings`, `settings_installed` |
| `tasksmith.tags` | `TagGroup`, `parse_tags`, `set_tags`, `summarize` |
| `tasksmith.tick` | `AdoptResult`, `FinishNodeResult`, `FinishNodeStatus`, `RecoverResult`, `RecoverStatus`, `SectionAssignment`, `SectionOutcome`, `TickResult`, `TickStatus`, `adopt_completions`, `aggregate_metrics`, `assign_sections`, `finish_node`, `recover`, `tick` |
| `tasksmith.transition` | `InvalidTaskStateError`, `RollupResult`, `finish_running_task`, `pipeline_status_comment`, `rollup_parent_of_task`, `transition_task` |

## Errors and exit codes

Structured errors use a `code` from `CliError` in `tasksmith.frontend` or from the `code` of a `tasksmith.TasksmithError`. Exit codes: `CLI_USAGE`, `SECTIONS_UNKNOWN_KEY`, `SECTIONS_INVALID` and `REMOVED_ENV` → `2`; every other code → `1` (`_emit_error`).

| Code | When | Exit |
|------|------|------|
| `CLI_USAGE` | Wrong arguments or usage (including values turned into `CliError`, such as bad `tags` filters) | `2` |
| `SECTIONS_UNKNOWN_KEY` | `--sections-file` has unknown keys only (top-level or per section); the hint lists the allowed keys (`details.path`, `details.violations`) | `2` |
| `SECTIONS_INVALID` | `--sections-file` content fails validation, such as a wrongly typed `version`, `keywords` or `patterns` (`details.path`, `details.violations`) | `2` |
| `UNKNOWN_FIELD` | `update --set` names an unknown field or a field that is not allowed on update (`details.fields` lists names) | `1` |
| `NOT_FOUND` | Task id does not exist (`details.gid`) | `1` |
| `INVALID_STATE` | `done` / `cancel` / `reopen` / `approve` / `recover` / `finish-node` / `request-human` / `record-human-reply` is not valid for the current task state (`details.gid`) | `1` |
| `INVALID_VALUE` | A field value has the wrong shape; `tasksmith.intake.IntakeInputError`: a malformed due date, a broken `intake-seen.jsonl` line, or bad `mark_seen` / `register_items` arguments (the hint names the expected form or the ledger file and line) | `1` |
| `REMOVED_ENV` | `tasksmith.runtime.RemovedEnvError`: `TASKSMITH_ROOT` is set (the hint says to unset it and pass `--root DIR`) | `2` |
| `NOT_CONFIGURED` | `tasksmith.runtime.NotConfiguredError`: no task store or human channel is installed | `1` |
| `STORE_ERROR` | `TaskStoreError` from the store that is not an Asana error | `1` |
| `STORE_CORRUPT` | `TaskDataCorruptError` from `tasksmith.store`: a local task file exists but is not valid JSON (`details.gid`, `details.path`) | `1` |
| `ASANA_ERROR` | `AsanaError` from the Asana store | `1` |
| `ASANA_CONFIG` | `AsanaConfigError`: invalid Asana client configuration | `1` |
| `ASANA_API` | `AsanaAPIError`: HTTP error or malformed Asana API response | `1` |
| `ASANA_RATE_LIMIT` | `AsanaRateLimitError`: Asana rate limit after retries | `1` |
| `ENGINE_UNAVAILABLE` | `EngineUnavailable`: no engine is available now; retry later | `1` |
| `ENGINE_FAILED` | `EngineFailed`: the LLM job failed or returned an empty result | `1` |
| `QUOTA_SETUP` | `QuotaSetupError`: `ghdag.quota.QuotaGate` or its `snapshot` cannot be used | `1` |
| `INVALID_SETTINGS` | `InvalidSettingsError`: `Settings(...)` got a value of the wrong shape (`details.field`, `details.value`) | `1` |
| `PENDING_STATE` | `PendingStateError` from `tasksmith.pending`: `pending.json` exists but cannot be read, is not JSON, or is not an object (`details.path`, `details.reason`) | `1` |
| `INTERNAL` | Any exception not mapped to the codes above | `1` |

Without `--json`, stderr gets `error[<CODE>]: <message>` and, when present, a second line `  hint: <hint>`.

With `--json`, the same stderr lines are printed and stdout gets `{"error": {"code", "message", "hint", "details"}}`. Argparse failures (missing required arguments, unknown flags) happen before `_emit_error`: stderr still shows the two `CLI_USAGE` lines, but no JSON is written (`_ArgParser.error` exits with code `2`).

## Extending

### Ports

Four ports define how tasksmith talks to storage, humans, execution, and LLM interpretation. Each has a bundled implementation and can be replaced.

| Port | Protocol | Bundled implementation | Install / replace |
|------|----------|------------------------|-------------------|
| Task store | `tasksmith.TaskStore` — `get_task`, `list_tasks`, `get_task_stories`, `create_task`, `create_subtask`, `update_task`, `add_comment`, `ai_actor_names` | `LocalTaskStore` | `tasksmith.runtime.set_task_store` (the CLI installs `LocalTaskStore` from `--root`) |
| Human channel | `tasksmith.human.HumanChannel` — `ask`, `follow_up`, `announce`, `link` | `tasksmith.file_channel.FileChannel` | `tasksmith.runtime.set_human_channel` |
| Executor | `tasksmith.execution.Executor` — `used`, `submit`, `failure` | `GhdagExecutor` | `tasksmith.execution.set_executor` |
| Thinker | `tasksmith.execution.Thinker` — `ask` | `GhdagThinker` | `tasksmith.execution.set_thinker` |

`GhdagExecutor` runs the `llm` step with ghdag permission `dangerous_full_access` by default; pass `permission=` (a name from `ghdag.llm.PERMISSIONS`) to choose another.

Hosts also call `tasksmith.settings.set_settings(Settings(...))` — including `Settings.probes` for custom EXTERNAL probes (see [Control metadata](#control-metadata)) and `Settings.executor_kinds` for non-`skill` executors — and may attach `tasksmith.events.EventSink` listeners. The CLI `--root` wires these four ports plus `Settings` with `LocalTaskStore`, `FileChannel`, and the ghdag-backed executor and thinker.

Task dicts from the store include `completed_at` (ISO 8601 UTC, or `None` when incomplete). `list_tasks` returns completed tasks as well.

#### Port contracts (implementations)

| Port | What callers must provide |
|------|---------------------------|
| `TaskStore` | Docstrings in `tasksmith.store.TaskStore` — task and story dict shapes, exceptions on missing ids |
| `HumanChannel` | `ask` returns an opaque ref; `follow_up` / `announce` / `link` behave as in `tasksmith.human.HumanChannel` |
| `Executor` | Idempotent `used` / `submit` / `failure`; custom executors must arrange `finish_node` with standard result markers (`tasksmith.execution.Executor`) |
| `Thinker` | `ask(prompt, *, weight, timeout) -> str` (core uses `weight="light"`, `timeout=600`) |
| `Probe` | Callable returning `ProbeResult` (`status` as `ProbeStatus`, optional `report`, `notify`) |
| `ExecutorKind` | `exists`, `executor`, optional `names` registered in `Settings.executor_kinds` |
| `EventSink` | Accept `TasksmithEvent` records (`tasksmith.events.EventSink`) |

### Asana as a task store

Use `AsanaTaskStore` when tasks should live in an Asana project instead of the bundled `LocalTaskStore`. Install tasksmith as usual, create Asana personal access tokens, then register the store before running the CLI or your host loop.

```python
import os

from tasksmith.asana import AsanaTaskStore
from tasksmith.runtime import set_task_store

store = AsanaTaskStore(
    writer_token=os.environ["ASANA_WRITER_TOKEN"],
    reader_token=os.environ.get("ASANA_READER_TOKEN"),
    project_gid=os.environ["ASANA_PROJECT_GID"],
)
set_task_store(store)
```

`AsanaTaskStore` accepts keyword-only arguments: `writer_token: str`, `reader_token: str | None = None`, `project_gid: str`, and `workspace_gid: str | None = None`. Omit `workspace_gid` when the default project is enough; the store resolves the workspace from the project on first use.

- **`writer_token`** — token for the AI Asana account that creates tasks, updates bodies, posts comments, and syncs tags. The display name of this account is what `ai_actor_names()` returns, so tasksmith can tell AI-written changes apart from human edits in the body.
- **`reader_token`** — optional token for a human-side account used only for reads. When omitted, `writer_token` is used for reads as well. Reader clients send only `GET` requests; non-GET calls on a reader client raise `AsanaConfigError`.
- **`set_task_store(store)`** — after registration, `tasksmith.runtime.task_store()` returns this instance. tasksmith does not construct an `AsanaTaskStore` from environment variables automatically; the host supplies tokens and project id explicitly.

#### Body and tags on Asana

Controlled `tasksmith/v1` bodies are stored in Asana `html_notes` (plain `notes` are used only for non-controlled text). Conversion uses `<body>`, `<h2>`, `<h3>`, `<ul>`, `<li>`, `<pre>`, and `<a>`; it does not emit `<p>`. If the converted HTML would exceed 60,000 characters, the store raises `TaskStoreError` before calling the API.

`state:` and `owner:` in the task body are authoritative. Asana tags named `state:*` and `owner:*` are index tags for listing and filtering; they mirror control metadata but are not the source of truth. The `tags:` field in control metadata is synchronized as normal user tags on the task.

#### Free-plan limits and fallbacks

Several Asana APIs return HTTP 402 on the free plan. tasksmith keeps pipeline semantics in the task body and store logic instead.

| Asana capability | On the free plan | tasksmith replacement |
|------------------|----------------|----------------------|
| Custom fields | API may return HTTP 402 | Keep `state:`, `owner:`, and other fields in `tasksmith/v1` control metadata |
| Task search | Search API may return HTTP 402 | List tasks in the project and match incomplete task names with a local case-insensitive substring filter |
| Dependencies | Dependency API may return HTTP 402 | Store dependent task GIDs in `depends_on:`; tasksmith enforces readiness from the body |

Search fallback also runs on some HTTP 400/403 responses in the implementation; for operators on the free plan, the important case is HTTP 402. Paid-only setup steps are not required in the README.

### Language packs

The bundled pack is English (`tasksmith.language_en.EN`). Hosts provide other languages by building a `LanguagePack` and calling `tasksmith.language.set_language(pack)` (`None` resets to English). `set_language` calls `validate_pack` and raises `ValueError` with one line per problem when headings, messages, violations, word_lists keys, or format-string placeholders diverge from `language_en.EN`.

A pack controls section headings and the strings tasksmith writes in comments and violation messages.
