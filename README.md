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

Python `>=3.14`. The only runtime dependency is `ghdag>=0.169.0`. `pyproject.toml` declares only that lower bound and no source, so install ghdag first. There is no console script; run the CLI as `python -m tasksmith`.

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

**Flows** (`dag` and `personal`): `dag` nodes form the dependency graph that `tick` drives; `personal` nodes only have their state synced.

**External nodes** wait on an outside condition instead of an executor or a human reply. During `tick`, tasksmith probes nodes that are `flow: dag`, `state: READY`, and `owner: EXTERNAL` once their scheduled time has passed. The keys that configure them are listed in [Control metadata](#control-metadata).

- **Built-in probes**: `time` marks the node `DONE` when due and uses its text parameter as the announcement body. `file_exists` completes when its path parameter exists (`~` is expanded).
- **Host probes**: `Settings(probes={"name": probe})` where `probe(task: dict, params: dict[str, str]) -> ProbeResult`. `ProbeResult.status` is a `ProbeStatus` (strings `done`, `continue`, `speak` are accepted): `done` (complete), `continue` (poll again), or `speak` (announce `report`, then poll again); other values raise `ValueError` at construction. `ProbeResult.notify` (default `True`) controls whether tasksmith sends the report through the human channel. A built-in probe name in `Settings.probes` raises `InvalidSettingsError`, and built-in probe names are always resolved before host probes.
- **Scheduling**: Outside the check window, the next check moves to the next window opening. During `Settings.quiet_hours`, probes are skipped unless the node opts in. Each `tick` runs at most `--max-external` nodes (default 3). Non-`done` outcomes and probe errors count as one check; when the count reaches the maximum, the node becomes `BLOCKED`. Invalid external settings or unknown probe names are sent to `REVIEW` by the design gate on `tick`. The tick message names the field, the bad value and the accepted form on every tick until the field is fixed and the task approved.
- **Notifications**: With a report target, `HumanChannel.follow_up`; otherwise `HumanChannel.announce(text)` (the bundled `FileChannel` appends to `.tasks/announcements.md`). The completion and exhaustion texts come from `language_en`.

**Body shape**: eight sections, with headings from the bundled English pack (`language_en`): `Objective`, `Deliverables`, `Procedure and constraints`, `Acceptance criteria`, `Open decisions`, `Working draft`, `References`, `Control metadata`. The `Control metadata` section holds `- key: value` lines (see [Control metadata](#control-metadata)); keys that start with `_` are internal and written by tasksmith. Humans may edit only `Working draft` and `Acceptance criteria`.

**Dependencies**: a node is not ready until every task id listed in `depends_on` is `DONE`.

**Tags** (`tasksmith.tags`): comma-separated names (`tasksmith.tags.parse_tags` / `set_tags`) that group tasks that came from the same meeting or request. Sections differ from tags: sections are a small set of host-defined lanes with one section per task; tags grow at registration time and a task may carry several. A tag group is **finished** when `tasksmith.tags.summarize` finds at least one completed task and zero incomplete ones among parentless tasks and their direct children sharing that tag; `finished_at` is the maximum `completed_at` among completed tasks in the group.

### Replies to a human request

`record_human_reply` (CLI `record-human-reply`) accepts a reply only for a `WAITING_HUMAN` or `REVIEW` task, and only when the ref belongs to that task. The `Thinker` returns one JSON object with a decision, and fixed checks (`collect_human_reply_violations`) run before anything is written. The shape of that object is printed by `tasksmith schema show human-reply`.

| Decision | Effect |
|----------|--------|
| `approve`, `done` | Records the decision in `Working draft`, empties `Open decisions`, moves to `DONE`. A task with labelled choices needs a valid `choice`; without one the reply is asked back |
| `revise` | Adds the instruction to `Working draft`, moves to `READY` |
| `reject` | Adds the note to `Working draft`, moves to `BLOCKED` |
| `fill` | Writes the non-empty answers (executor, deliverables, acceptance criteria, chosen option; `judgment_choice` must be one of the task's choices) into the body; moves to `READY` when no design gate violation is left, otherwise keeps the state (and reports it) and lists the remaining violations in a comment |
| `replan` | Sets a new `due_on` (required, later than today), restarts `_waiting_since`, resets `_reminded_count` to 0, increases `_replan_count`; the state does not change. `cascade` (a boolean) is required |
| `defer` | The same as `replan` without `cascade` and `split` |
| `unclear` | Moves to `REVIEW` |

- With `cascade`, `replan` also shifts tasks that depend directly on this one by the same number of days. This needs a `due_on` on the task. It skips tasks that are `DONE` or `BLOCKED`, tasks without a `due_on`, and tasks already due on or after the new date. With `split`, it creates one `HUMAN` subtask in `REVIEW` per title, due on the new date.
- When the checks reject the interpretation, the task moves to `REVIEW`. For this case, for `unclear` and for an incomplete `fill`, tasksmith asks back once per request.
- A reminder option can be chosen by its label (`R1`–`R4`) in `choice`. The action and the date come from the reminder, not from the interpretation: `R1` restarts the wait (same `due_on`, no `_replan_count` change), `R2` and `R3` defer to the date shown in the reminder, `R4` withdraws (`BLOCKED`). The result has `choice` `None`, and `Open decisions` is not touched.
- The prompt contains today's date (in `Settings.timezone`, with its English weekday) and the reminder options of the current wait.
- `defer`, `replan` and an incomplete `fill` keep the state, and the result, the comment and the metrics record report the stored state.
- When the task body or its completed flag changes while the `Thinker` is reading, nothing is written: the result has the decision `not_applied`, a notice is posted in the request thread and the pending ref stays. This is a check before writing, not a lock.
- The original message and the interpretation are kept in a task comment.
- When the `Thinker` fails, the state does not change, an installed human channel gets a notice, and the exception is raised, so the same reply can be recorded again.

### Reminders

`tick` reminds a `WAITING_HUMAN` task when the time since `_waiting_since` reaches `remind_after_hours * (2^(n+1) - 1)` hours, where `n` is the number of reminders already sent (`_reminded_count`). With the default of 24 hours that is 1, 3 and 7 days. After `remind_max_count` reminders (default 3), the next one that falls due moves the task to `REVIEW` instead. A task without `_waiting_since` is not reminded, and a task without a pending ref moves to `BLOCKED` when its reminder falls due. `_remind: off` in the body turns reminders off for that task. Reminder options are labelled `R1` (handle today, restart the wait), `R2` (defer to the day after `due_on`), `R3` (defer to next Monday) and `R4` (withdraw); `R2` and `R3` appear only for a task with `due_on`. The labels never clash with task choices (`A`–`Z`). They are stored in `_remind_options` for the current wait.

### Changes made by a person in the store

- **Completed in the store**: a task whose body says `READY`, `REVIEW`, `WAITING_HUMAN` or `BLOCKED` becomes `DONE` on the next `tick`. A task in another state, such as `RUNNING`, is reported as `drift` instead, because its job still writes the body.
- **Reopened in the store**: a task whose body says `DONE` but that is not completed in the store goes to `REVIEW` when it is `flow: dag`, and to `READY` otherwise.
- **Body edited**: `reconcile` reports a body edit by an account that is not in `ai_actor_names()` as `drift` and never reverts it. This check covers only tasks that fall in no other category, mostly `RUNNING` ones, and is skipped when `ai_actor_names()` is empty. When the lookup fails, the tick also reports the cause (`ai actor name lookup failed (...)`), and the next tick tries again.

## Control metadata

Keys in the **Control metadata** section that the core reads (from `src/tasksmith/`). This table is the only place that explains external node keys.

`state`, `owner`, `flow`, `executor`, `start_on` and `not_before` are checked when written through the Python functions (`build_controlled_notes`, `update_meta_field`, `set_start_on`); a bad value raises `InvalidValueError`. A task whose `owner` or `state` line already holds an unknown value is listed by `reconcile` as `unmanaged` with a warning that names the fix; the text output of `reconcile` prints each warning as a `warning:` line.

| Key | Who sets | Meaning |
|-----|----------|---------|
| `format` | Core / templates | `tasksmith/v1` marker |
| `state` | Core / operators | Pipeline state |
| `owner` | Core / operators | `HUMAN` / `AI` / `EXTERNAL` |
| `flow` | Core / operators (`add --set`, `update --set`, intake `flow`, MCP) | `dag` or `personal`. Default: `personal` for `HUMAN`, `dag` otherwise; an owner change resets it unless `flow` is passed in the same call. `EXTERNAL` tasks keep `dag` |
| `executor` | Operators | `<kind>:<name>` when `owner: AI` |
| `depends_on` | Operators | Comma-separated task ids |
| `inputs` / `outputs` | Operators | Opaque labels (finish_node digest) |
| `tags` | Operators | Comma-separated tag names |
| `section` | Operators / assign_sections | Section id |
| `start_on` | Operators | `YYYY-MM-DD` earliest start date; tick holds AI nodes until this date in `Settings.timezone` |
| `not_before` | Operators (`update --set`) | `YYYY-MM-DDTHH:MM`, optional offset; tick holds the node until then |
| `location` | Operators | Parent location hint for reconcile |
| `check` / `check_at` | EXTERNAL setup | `check`: probe name, a built-in probe or a name in `Settings.probes`; `check_at`: `YYYY-MM-DDTHH:MM` time of the next probe (without an offset it uses `Settings.timezone`) |
| `check_every` / `check_max` | EXTERNAL setup | Required positive integers (`external add` defaults: 60 and 5); `check_every` is the retry interval and `check_max` the attempt limit before `BLOCKED` |
| `check_window` / `check_params` / `report_to` / `check_in_quiet` | EXTERNAL setup | All optional: `HH:MM-HH:MM` probe window (midnight wrap allowed); JSON object of strings passed to the probe; target for `HumanChannel.follow_up`; `yes` allows probes during `quiet_hours` |
| `_checks` | Core | External probe attempt count |
| `_remind` | Operators | `off` disables reminders |
| `_waiting_since` | Core | ISO timestamp when human wait started |
| `_reminded_count` | Core | Human reminder count |
| `_remind_options` | Core | Reminder options shown in the current wait (labels and dates) |
| `_request_id` | Core | Human channel request ref |
| `_andon_id` | Host / human channel | Andon ref; an error is raised if it is set without `_request_id` |
| `_review_requested` | Core | ISO timestamp when the review was requested (written by `request_review`) |
| `_replan_count` | Core | Human replan generation |
| `_section_unresolved` | Core | Section assignment failure marker |

## Configuration

Settings come from one of two sources, and the later `set_settings` call replaces the earlier one. With `--root`, the CLI builds a `Settings` from its flags (`--timezone`, `--sections-file`) plus the `Settings` field defaults and installs it with `set_settings`, replacing any `Settings` installed before; the exception is `fields`, which keeps `Settings` that are already installed. A library host calls `set_settings(Settings(...))` itself, and every field it does not pass takes the dataclass default. The CLI exits `2` if `TASKSMITH_ROOT` is set.

### Settings

`Settings` is a frozen dataclass; pass keyword arguments only (`tasksmith.settings.set_settings`).

| Field | Required | Default | Use |
|-------|----------|---------|-----|
| `state_dir` | yes | — | Directory for `pending.json`, `metrics.jsonl`, `digest.json`, `intake-seen.jsonl` |
| `project_id` | yes | — | Default project id (may be `None` locally) |
| `executor_exists` | yes | — | Callable `exists(name: str) -> bool` checking executor name availability |
| `executor_kinds` | no | `{}` | Map kind name → `ExecutorKind` (a mapping; every value an `ExecutorKind`) |
| `request_channel_id` | no | `None` | Channel id for human requests |
| `timezone` | no | `"UTC"` | IANA zone for local timestamps and external scheduling; a `str` that `zoneinfo.ZoneInfo` loads |
| `sections` | no | `None` | `SectionsConfig` for `assign_sections` |
| `remind_after_hours` | no | `24` | First human reminder threshold; `int` >= 1 |
| `remind_max_count` | no | `3` | Max reminders per wait; `int` >= 0 |
| `review_daily_cap` | no | `3` | Max review requests sent per day (`request_review_batch`; one tick sends at most the smaller of `--max-review` and the rest of the cap). The day changes at the end of `quiet_hours`, or at 08:00 in `timezone` when `quiet_hours` is not set. Does not affect the daily review digest; `int` >= 0 |
| `quiet_hours` | no | `None` | `(start, end)` `HH:MM` pair in `timezone`; `None` or a tuple / list of exactly two `HH:MM` strings |
| `digest_at` | no | `None` | Earliest local time for the daily review digest (REVIEW, overdue, inverted periods). The digest is posted once per day, on the first tick at or after this time in `timezone`; `None` means no waiting for a time, so the first tick of the day with something to report posts it. `None` or one `HH:MM` string |
| `probes` | no | `{}` | Custom external probes |

A value of the wrong shape (including a `bool` for the integer fields, a non-callable `executor_exists`, `executor_kinds` or `probes` that is not a mapping, a value in `executor_kinds` that is not an `ExecutorKind`, a non-callable value in `probes`, `skill` in `executor_kinds` or a built-in name in `probes`) raises `tasksmith.settings.InvalidSettingsError` when `Settings` is constructed.

### Settings file

A library host that keeps settings in a JSON file reads it with `load_settings_file`:

```json
{
  "state_dir": ".tasks/state",
  "project_id": "1200000000000000",
  "timezone": "Asia/Tokyo",
  "quiet_hours": ["22:00", "08:00"],
  "digest_at": "09:00",
  "review_daily_cap": 5
}
```

```python
from tasksmith.settings import load_settings_file, set_settings

set_settings(load_settings_file(path, executor_exists=my_executor_exists))
```

- Allowed keys are `SETTINGS_FILE_KEYS`: `state_dir`, `project_id`, `request_channel_id`, `timezone`, `remind_after_hours`, `remind_max_count`, `review_daily_cap`, `quiet_hours`, `digest_at`. `executor_exists` is required; `executor_kinds`, `probes` and `sections` are keyword arguments, not file keys.
- An unknown key or a value of the wrong shape raises `InvalidSettingsError` (code `INVALID_SETTINGS`); nothing falls back to a default. Omitted keys take the `Settings` defaults.
- `state_dir` is given either in the file or with the `state_dir` keyword, not both and not neither. A relative path in the file is resolved against the directory of the file.
- `load_settings_file` returns the `Settings` and does not install it. Hosts that parse their own format call `settings_from_mapping(mapping, executor_exists=..., base_dir=...)`.
- Print the JSON Schema with `tasksmith schema show settings`.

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
python -m tasksmith [--root DIR] [--queue-dir DIR] [--route ENGINE[:MODEL]]... [--permission NAME] [--timezone TZ] COMMAND ...
```

| Flag | Meaning |
|------|---------|
| `--root` | Local store root (the directory must exist) |
| `--queue-dir` | Ghdag queue directory (default `<root>/jobs` when `--root` is set) |
| `--route` | Engine[:model] route (repeatable). Required for `tick` and `record-human-reply` with `--root` and no host-injected executor/thinker |
| `--permission` | Ghdag permission for the `llm` step, one of the names in `ghdag.llm.PERMISSIONS` (default `readonly_observe`, read-only); `finish-node` uses it only for its failure comment |
| `--timezone` | IANA timezone for `Settings.timezone` with `--root` (default `UTC`) |

`--timezone` and `--sections-file` require `--root`; `fields`, `schema list` and `schema show` do not. Every command except `mcp` accepts `--json`. `--dry-run` is accepted by the commands that write the store. `--project PROJECT_GID` is accepted by `list`, `tags`, `intake`, `add`, `external add`, `reconcile`, `tick`, `section`, `adopt`, `recover`, `request-human` and `record-human-reply`.

| Command | Arguments (required flags) | What it does | Writes |
|---------|----------------------------|--------------|--------|
| `fields` | | List task field definitions | no |
| `schema list` | | List bundled JSON Schema names | no |
| `schema show` | `NAME` (`human-reply`, `intake-items`, `sections` or `settings`) | Print one bundled JSON Schema (draft 2020-12) for a hand-written input file or for the reply a `Thinker` returns | no |
| `list` | | List tasks with filters | no |
| `show` | `task_gid`; `--history N` (default `5`) | Show one task and its latest stories | no |
| `tags` | `--finished-since`, `--finished-until` (ISO instants; `--finished-until` is exclusive) | Summarize tasks by tag | no |
| `intake` | `--items`, `--tag` | Register tasks from a JSON array of items | yes |
| `add` | `--name`, `--tag`; `--set field=value` (repeatable), `--due YYYY-MM-DD`, `--reference` | Register one task | yes |
| `intake-seen` | `--unseen ID` (repeatable) | Query the intake seen ledger | no |
| `external add` | `--title`, `--check`, `--at` / `--in` | Create an EXTERNAL task | yes |
| `update` | `task_gid`; `--set field=value` (repeatable), `--add-tag`, `--remove-tag`, `--due YYYY-MM-DD` | Patch task fields and tags | yes |
| `done` / `cancel` / `approve` | `task_gid`; `--note` | Mark done; cancel (`DONE`, `RUNNING` and `CANCELLED` tasks cannot be cancelled); move a `REVIEW` task to `READY` | yes |
| `reopen` | `task_gid` | Move a `DONE`, `BLOCKED` or `CANCELLED` task back to `READY` | yes |
| `comment` | `task_gid`; `--text` | Append a comment | yes |
| `reconcile` | | Classify incomplete tasks | no |
| `tick` | | Advance the pipeline | yes |
| `section` | `--max-section N` (default `200`, `>=0`); `--sections-file` (required with `--root` unless sections are installed) | Assign section metadata | yes |
| `adopt` | `--max-adopt N` (default `10`) | Adopt store completion flags into pipeline state | yes |
| `finish-node` | `task_gid`; `--result`, `--meta-digest` | Apply a ghdag job result to a task | yes |
| `recover` | `task_gid` | Retry a stuck AI node (exit `1` when it cannot be recovered) | yes |
| `request-human` | `task_gid` | Send a human request | yes |
| `record-human-reply` | `task_gid`; `--message`, `--ref` | Record and interpret a human reply (needs `--route` or a host thinker) | yes |
| `metrics` | `--days N` (default `7`, `>=1`) | Rolling metrics from `state/metrics.jsonl` | no |
| `mcp` | | Start the MCP server (see MCP server) | no |

| Flag | Default | Meaning |
|------|---------|---------|
| `tick --max` | `1` when unset | Max concurrent AI runs (`>=0`) |
| `tick --max-human` / `--max-review` / `--max-rollup` | `3` / `1` / `5` | Max human requests, review transitions, rollup actions |
| `tick --max-adopt` / `--max-section` / `--max-external` | `10` / `5` / `3` | Max adoptions, section assignments, external probes. `--sections-file` takes section rules JSON (schema: `tasksmith schema show sections`) |
| `list --status` / `--sort` | `open` / `due` | `open`, `done` or `all`; `due` or `id` |
| `list --owner` / `--tag` / `--due-before` | none | Filter by owner (`AI`, `HUMAN` or `EXTERNAL`), tag, due date before `YYYY-MM-DD`; a `--due-before` value that is not a `YYYY-MM-DD` calendar date, or an unknown owner, fails with `INVALID_VALUE` |
| `list --executor` / `--overdue` | none / off | Exact-match executor such as `skill:demo`; only open tasks due before today in the configured timezone |
| `external add --every` / `--check-max` | `60` / `5` | Check interval in minutes; max check attempts |
| `external add --at` / `--in` | none | Exactly one: `YYYY-MM-DDTHH:MM` or minutes from now |
| `external add --window` / `--report-to` / `--param` / `--depends-on` / `--tag` | none | Check window `HH:MM-HH:MM`; report destination; repeatable probe `key=value`, dependency gid, tag |
| `intake --tag` / `--reference` | none | Required repeatable tag; reference text stored in `References` |

### Intake items

`--items` is a JSON file holding an array of objects. Print its JSON Schema with `tasksmith schema show intake-items`.

| Key | Role |
|-----|------|
| `text` | Required task title / objective source |
| `owner` | `HUMAN` or `AI` (default `HUMAN`) |
| `flow` | `dag` or `personal`; default by owner (see below) |
| `register` | `true` / `false` (default `true`); `false` skips creation |
| `reason` | Text recorded when `register` is `false` |
| `source_id` | Optional stable id for the intake-seen ledger |
| `name`, `due_on`, `section`, `executor`, `depends_on`, `start_on`, `not_before`, `location`, `tags`, `objective`, `deliverables`, `procedure`, `acceptance`, `judgments`, `references`, `parent` | Same fields as `update --set` (list them with `fields`) |

Created tasks use `state: REVIEW` and use `flow` when given; otherwise `HUMAN` gets `flow: personal` and `AI` gets `flow: dag`. Duplicate suppression: among parentless tasks in the same project (including completed ones), no task is created when one with the same `text` already carries one of the given tags; a repeated `text` within one call is skipped too (reason `already registered`). `intake` exits `0` when `failed` is empty, `1` otherwise, and `2` when `--items` or `--tag` is missing or the items file is invalid. Each entry of `failed` is `{"text", "error", "code", "hint"}`: `code` is an error code from the error-code table and `hint` says how to fix the item (close matches for an unknown key, or the accepted keys). Each failed item is printed on stderr as `failed: <text> <reason>`, without the hint.

### JSON output

Each row of `list` has a `problem` key: the text describing an unknown `owner` or `state` value, or `null`. The text output of `list` appends it as `problem: ...` to such lines.

With `--json`, `reconcile`, `show` and `list` identify tasks by `gid`; `tick` and `recover` use `task_gid`. `intake` and `add` print `{"created", "skipped", "failed"}` (each `failed` entry is `{"text", "error", "code", "hint"}`), `external add` prints `{"gid": ...}`, and `intake-seen` prints `{"count": n}` or, with `--unseen`, a list. Failures print the error object described in [Errors and exit codes](#errors-and-exit-codes).

## MCP server

Start with `python -m tasksmith --root DIR mcp`; the global options from [CLI](#cli) apply. The server speaks newline-delimited JSON-RPC 2.0 on stdio with `protocolVersion` `2025-06-18`. Methods: `initialize`, `ping`, `tools/list`, `tools/call`; notifications get no response.

Embedding applications call `tasksmith.mcp.serve(stdin, stdout, *, extra_instructions=None)`. With `extra_instructions`, the `initialize` instructions are the bundled text, a blank line, then the given text (stripped); a `None` or blank value leaves the bundled text unchanged.

The full guidance for clients is the skill `tasksmith-mcp`, shipped in the package as `tasksmith/skills/tasksmith-mcp/SKILL.md` (in the sdist under `src/`). The `initialize` instructions keep only the safety rules and give the absolute path of that file. Print the path with:

```
python -c "import tasksmith, pathlib; print(pathlib.Path(tasksmith.__file__).parent / 'skills/tasksmith-mcp/SKILL.md')"
```

| Tool | CLI command | `readOnlyHint` | `destructiveHint` |
|------|-------------|----------------|-------------------|
| `tasksmith_fields` | `fields` | true | false |
| `tasksmith_list` | `list` | true | false |
| `tasksmith_show` | `show` | true | false |
| `tasksmith_tags` | `tags` | true | false |
| `tasksmith_intake_seen` | `intake-seen` | true | false |
| `tasksmith_create` | `intake` | false | false |
| `tasksmith_external_add` | `external add` | false | false |
| `tasksmith_update` | `update` | false | false |
| `tasksmith_comment` | `comment` | false | false |
| `tasksmith_reopen` | `reopen` | false | false |
| `tasksmith_done` | `done` | false | true |
| `tasksmith_cancel` | `cancel` | false | true |
| `tasksmith_approve` | `approve` | false | true |

Every write tool accepts `dry_run`. The `tasksmith_create` and `tasksmith_update` argument schemas are built from `FIELDS`, so a new field definition extends them.

On success, `content[0].text` holds the payload as JSON and `isError` is `false`; `structuredContent` is set only when the payload is an object. A tool failure returns `isError: true` with `error[<code>]: <message>` as text. `tasksmith_create` with failed items returns `isError: true` and the full payload. An unknown tool or non-object `arguments` gives a JSON-RPC error `-32602`.

Commands without a tool: `add` (pass one item to `tasksmith_create`), `mcp`, `reconcile`, `tick`, `section`, `adopt`, `finish-node`, `recover`, `request-human`, `record-human-reply` and `metrics`.

Example client permissions (Claude Code, tool ids `mcp__tasksmith__<tool>`): `allow` the read-only tools plus `tasksmith_create`, `tasksmith_comment` and `tasksmith_external_add`; `ask` for `tasksmith_update`, `tasksmith_reopen`, `tasksmith_done`, `tasksmith_cancel` and `tasksmith_approve`.

## Public API

The table below is the public API. Any module or name not listed is internal and may change or disappear between versions, even when it is in a module's `__all__`. The task fields are listed by `python -m tasksmith fields`.

| Module | Names |
|--------|-------|
| `tasksmith` | `LocalTaskStore`, `TaskNotFoundError`, `TaskStore`, `TaskStoreError`, `TasksmithError`, `__version__` |
| `tasksmith.asana` | `AsanaAPIError`, `AsanaClient`, `AsanaConfigError`, `AsanaError`, `AsanaRateLimitError`, `AsanaTaskStore` |
| `tasksmith.body` | `FORMAT_MARKER`, `FORMAT_VERSION`, `build_controlled_notes`, `format_version`, `is_controlled_notes`, `parse_meta_field`, `parse_sections`, `parse_start_on`, `parse_state`, `set_start_on`, `task_state`, `update_meta_field` |
| `tasksmith.cli` | `main` |
| `tasksmith.events` | `EventKind`, `EventSink`, `NullSink`, `TasksmithEvent`, `safe_emit`, `utc_now_iso` |
| `tasksmith.execution` | `EngineFailed`, `EngineUnavailable`, `Executor`, `ExecutorKind`, `GhdagExecutor`, `GhdagThinker`, `QuotaSetupError`, `Thinker`, `executor`, `executor_kind`, `parse_executor`, `set_executor`, `set_thinker`, `thinker` |
| `tasksmith.external` | `ExternalValueError`, `Probe`, `ProbeResult`, `ProbeStatus`, `new_external_body`, `parse_check_at`, `parse_check_params` |
| `tasksmith.fields` | `FieldValueError` |
| `tasksmith.file_channel` | `FileChannel` |
| `tasksmith.gates` | `check_design_doc` |
| `tasksmith.human` | `HumanChannel`, `RequestHumanResult`, `RecordHumanReplyResult`, `request_human`, `record_human_reply` |
| `tasksmith.intake` | `IntakeInputError`, `IntakeResult`, `mark_seen`, `register_items`, `seen_ids`, `unseen` |
| `tasksmith.language` | `LanguagePack`, `SECTION_IDS`, `language`, `language_installed`, `set_language`, `validate_pack` |
| `tasksmith.language_en` | `EN` |
| `tasksmith.mcp` | `serve` |
| `tasksmith.model` | `FlowType`, `OwnerType`, `PipelineState`, `Violation` |
| `tasksmith.reconcile` | `ReconcileCategory`, `ReconcileNode`, `ReconcileResult`, `reconcile` |
| `tasksmith.runtime` | `NotConfiguredError`, `RemovedEnvError`, `RequestChannelNotConfiguredError`, `event_sink`, `human_channel`, `human_channel_installed`, `set_event_sink`, `set_human_channel`, `set_task_store`, `task_store` |
| `tasksmith.sections` | `SectionDef`, `SectionsConfig`, `classify_section`, `sections_config_from_mapping` |
| `tasksmith.settings` | `HHMM_PATTERN`, `InvalidSettingsError`, `SETTINGS_FILE_KEYS`, `Settings`, `load_settings_file`, `set_settings`, `settings`, `settings_from_mapping`, `settings_installed` |
| `tasksmith.tags` | `TagGroup`, `parse_tags`, `set_tags`, `summarize` |
| `tasksmith.tick` | `AdoptResult`, `FinishNodeResult`, `FinishNodeStatus`, `RecoverResult`, `RecoverStatus`, `SectionAssignment`, `SectionOutcome`, `TickResult`, `TickStatus`, `adopt_completions`, `aggregate_metrics`, `assign_sections`, `finish_node`, `recover`, `tick` |
| `tasksmith.transition` | `InvalidTaskStateError`, `InvalidValueError`, `pipeline_status_comment`, `transition_task` |

## Errors and exit codes

| Exit | Meaning |
|------|---------|
| `0` | Success |
| `1` | An error whose code is not in the `2` row; also `intake` with failed items and `recover` when the node cannot be recovered |
| `2` | `CLI_USAGE`, `SECTIONS_UNKNOWN_KEY`, `SECTIONS_INVALID`, `REMOVED_ENV`, including argument parsing failures |

| Code | When | Exit | Public exception |
|------|------|------|------------------|
| `CLI_USAGE` | Wrong arguments or usage, including argument parsing failures and bad `tags` filters | `2` |  |
| `SECTIONS_UNKNOWN_KEY` | `--sections-file` has unknown keys only; the hint lists the allowed keys (`details.path`, `details.violations`) | `2` |  |
| `SECTIONS_INVALID` | `--sections-file` content fails validation, such as a wrongly typed `version`, `project_gid`, `id`, `gid`, `name`, `default`, `keywords` (or one of its items) or `patterns` (`details.path`, `details.violations`) | `2` |  |
| `UNKNOWN_FIELD` | `update --set` names an unknown field or one not allowed on update (`details.fields`) | `1` |  |
| `NOT_FOUND` | Task id does not exist (`details.gid`) | `1` | `tasksmith.TaskNotFoundError` |
| `INVALID_STATE` | The command is not valid for the current task state, including a disallowed transition or a task without a state line or fixed-format body (`details.gid`) | `1` | `tasksmith.transition.InvalidTaskStateError` |
| `INVALID_VALUE` | A field value has the wrong shape, such as a malformed due date, a broken `intake-seen.jsonl` line, a wrong `status`, `sort`, `due_before` or `owner` for `list`, an `update` without changes, unusable `comment` text, a malformed subtask row, a negative `--max*` limit, a missing or unreadable result file, a missing LLM job completion marker, a tag name with a comma or line break, a body that is not in the fixed format, a time that is not `HH:MM`, a language pack with problems, an unknown schema name, an executor/thinker route that is empty, has an unknown weight or permission, has an entry that is not an (engine, model) pair of strings, or names an engine ghdag does not know, an `ExecutorKind` whose `exists` or `names` is not callable, or a `TasksmithEvent` with an unknown `kind` | `1` | `tasksmith.intake.IntakeInputError`, `tasksmith.transition.InvalidValueError`, `tasksmith.external.ExternalValueError`, `tasksmith.fields.FieldValueError` |
| `REMOVED_ENV` | `TASKSMITH_ROOT` is set; unset it and pass `--root DIR` | `2` | `tasksmith.runtime.RemovedEnvError` |
| `NOT_CONFIGURED` | No task store, human channel, `Settings`, `Thinker` or `Executor` is installed, `Settings.request_channel_id` is not set, or an external check has no registered probe | `1` | `tasksmith.runtime.NotConfiguredError`, `tasksmith.runtime.RequestChannelNotConfiguredError` |
| `STORE_ERROR` | A store failure that is not an Asana error | `1` | `tasksmith.TaskStoreError` |
| `STORE_CORRUPT` | A local task file or its comment file exists but is not valid JSON or UTF-8, or is valid JSON of the wrong shape (not an object, or a known key with the wrong type; `details.key` and `details.expected` name it); a comment file error also names the damaged line (`details.gid`, `details.path`, and `details.line` for a comment line) | `1` |  |
| `ASANA_ERROR` | Generic error from the Asana store | `1` | `tasksmith.asana.AsanaError` |
| `ASANA_CONFIG` | Invalid Asana client configuration | `1` | `tasksmith.asana.AsanaConfigError` |
| `ASANA_API` | HTTP error or malformed Asana API response | `1` | `tasksmith.asana.AsanaAPIError` |
| `ASANA_RATE_LIMIT` | Asana rate limit after retries | `1` | `tasksmith.asana.AsanaRateLimitError` |
| `ENGINE_UNAVAILABLE` | No engine is available now; retry later | `1` | `tasksmith.execution.EngineUnavailable` |
| `ENGINE_FAILED` | The LLM job failed or returned an empty result | `1` | `tasksmith.execution.EngineFailed` |
| `QUOTA_SETUP` | `ghdag.quota.QuotaGate` or its `snapshot` cannot be used | `1` | `tasksmith.execution.QuotaSetupError` |
| `INVALID_SETTINGS` | `Settings(...)`, `settings_from_mapping` or `load_settings_file` got a value of the wrong shape, an unknown key, or an unreadable file (`details.field`, `details.value`; the `executor_kinds` and `probes` value errors add `details.key`; file errors add `details.path`) | `1` | `tasksmith.settings.InvalidSettingsError` |
| `PENDING_STATE` | `pending.json` exists but cannot be read, is not JSON, is not an object, or holds a damaged entry (not an object, no `loop_id`, or a `question_id` that is neither string nor null; `details.path`, `details.key`, `details.reason`) | `1` |  |
| `INTERNAL` | Any exception not mapped to the codes above | `1` |  |
| `TOOL_FAILED` | Returned only by the MCP server: a tool error payload had no `code` | none (MCP only) |  |
| `INTAKE_FAILED` | Returned only by the MCP server: `tasksmith_create` had failed items | none (MCP only) |  |

The CLI prints `error[<CODE>]: <message>` and, when there is a hint, `  hint: <hint>` on stderr; with `--json`, stdout also gets `{"error": {"code", "message", "hint", "details"}}`. Argument parsing failures print the stderr lines only, also with `--json`. Without `--json`, the output is the two stderr lines only.

```
$ python -m tasksmith --root DIR show 999 --json
error[NOT_FOUND]: task not found: 999
  hint: run 'tasksmith list' to find task ids
{
  "error": {
    "code": "NOT_FOUND",
    "message": "task not found: 999",
    "hint": "run 'tasksmith list' to find task ids",
    "details": {
      "gid": "999"
    }
  }
}
```

## Extending

### Ports

| Port | Protocol and methods | Bundled implementation | Install | Contract |
|------|----------------------|------------------------|---------|----------|
| Task store | `tasksmith.TaskStore`: `get_task`, `list_tasks`, `get_task_stories`, `create_task`, `create_subtask`, `update_task`, `add_comment`, `ai_actor_names` | `LocalTaskStore` | `tasksmith.runtime.set_task_store` | Task and story dict shapes and exceptions on missing ids are in the `tasksmith.store.TaskStore` docstrings; task dicts include `completed_at` (ISO 8601 UTC or `None`) and `list_tasks` returns completed tasks too |
| Human channel | `tasksmith.human.HumanChannel`: `ask`, `follow_up`, `announce`, `link` | `tasksmith.file_channel.FileChannel` | `tasksmith.runtime.set_human_channel` | `ask` returns an opaque ref; `follow_up`, `announce` and `link` behave as in `HumanChannel` |
| Executor | `tasksmith.execution.Executor`: `used`, `submit`, `failure` | `GhdagExecutor` | `tasksmith.execution.set_executor` | `used`, `submit` and `failure` are idempotent; a custom executor must arrange `finish_node` with the standard result markers |
| Thinker | `tasksmith.execution.Thinker`: `ask` | `GhdagThinker` | `tasksmith.execution.set_thinker` | `ask(prompt, *, weight, timeout) -> str`; core uses `weight="light"`, `timeout=600`; the reply to `record_human_reply` must contain one JSON object matching `tasksmith schema show human-reply` |

`GhdagExecutor` runs the `llm` step with ghdag permission `readonly_observe` by default; pass `permission=` (a name from `ghdag.llm.PERMISSIONS`) to choose another, for example `permission="dangerous_full_access"` to restore the earlier behavior for tasks that must write. The permission name shows in the RUNNING comment, and in the BLOCKED comment when a run fails. Other extension points:
- `Probe`: a callable returning `ProbeResult` (`status` as `ProbeStatus`, optional `report`, `notify`), registered in `Settings.probes`, which must be a mapping of callables (see [Control metadata](#control-metadata)).
- `ExecutorKind`: `exists` (callable `exists(name: str) -> bool`), `executor` and optional `names` (`None` or callable `names() -> Sequence[str]`), checked when built and registered in `Settings.executor_kinds` for non-`skill` executors.
- `EventSink`: accepts `TasksmithEvent` records (`tasksmith.events.EventSink`); a `TasksmithEvent` refuses a `kind` that is not in `EVENT_KINDS`. Install it with `tasksmith.runtime.set_event_sink(sink)`; `tasksmith.cli.main`, the MCP tools and the library functions then send their events to it. The `event_sink=` keyword overrides it per call, and `NullSink()` silences one call. The registration is per process, so an entry point that runs `finish-node` in a separate process must install the sink there too.

`GhdagExecutor` also provides `finish_retry`, which `tick` uses when an executor has it.

### Asana as a task store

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

`AsanaTaskStore` keeps tasks in an Asana project; the host supplies tokens and project id explicitly. The arguments are keyword-only: `writer_token: str`, `reader_token: str | None = None`, `project_gid: str`, `workspace_gid: str | None = None` (resolved from the project on first use when omitted). `writer_token` is the AI account that creates tasks, updates bodies, posts comments and syncs tags; its display name is what `ai_actor_names()` returns. When that lookup fails, `ai_actor_names()` returns an empty set without caching it and sets the public attribute `ai_actor_error` to the exception type and first message line (never the token or response body); a later success resets it to `None`. `reader_token` is an optional read-only account (`writer_token` is used when omitted); non-GET calls on a reader client raise `AsanaConfigError`.

Controlled bodies are stored in `html_notes`; HTML over 60,000 characters (`MAX_HTML_CHARS`) raises `TaskStoreError` before the API call. `state:` and `owner:` in the body are authoritative; `state:*` and `owner:*` tags are indexes. Several Asana APIs return HTTP 402 on the free plan, so tasksmith keeps those semantics in the body:

| Asana capability | tasksmith replacement |
|------------------|-----------------------|
| Custom fields | `state:`, `owner:` and other fields in `tasksmith/v1` control metadata |
| Task search | List project tasks and match incomplete names with a local case-insensitive substring filter |
| Dependencies | Dependent task GIDs in `depends_on:`; readiness is enforced from the body |

### Language packs

The bundled pack is English (`tasksmith.language_en.EN`). Hosts provide other languages by building a `LanguagePack` and calling `tasksmith.language.set_language(pack)` (`None` resets to English). `set_language` calls `validate_pack` and raises `InvalidValueError` (a `ValueError`) with one line per problem when headings, messages, violations, word_lists keys, or format-string placeholders diverge from `language_en.EN`. Every `word_lists` entry must be a non-empty list or tuple of non-empty strings (a bare string is rejected), and every `messages`, `violations` and `prompts` value must be a non-empty string. A pack controls section headings and the strings tasksmith writes in comments and violation messages.

## Architecture

Modules under `src/tasksmith/`, grouped by area; each appears in one row.

| Area | Modules | Role |
|------|---------|------|
| Entry points | `__init__`, `__main__` | Package exports and `python -m tasksmith` |
| Frontends | `cli`, `mcp`, `frontend`, `operations`, `ops`, `schemas` | CLI and MCP server over one command registry, shared error mapping, task operations on the field table |
| Pipeline | `tick`, `transition`, `reconcile`, `gates`, `sections` | Advance nodes, state transitions and rollup, read-only classification, design gates, section assignment |
| Human and external nodes | `human`, `file_channel`, `pending`, `external` | Human requests and replies, file-backed channel, pending ref map, EXTERNAL probes |
| Intake | `intake` | Register tasks from line items with shared tags |
| Execution | `execution` | AI node execution through ghdag |
| Task body and fields | `body`, `model`, `fields`, `tags`, `_dates` | `tasksmith/v1` body format, vocabulary, field definitions, tag summaries |
| Storage | `store`, `local`, `_filelock` | TaskStore port, local file store, POSIX file locks |
| Asana | `asana` | Asana-backed store and REST helpers |
| Host wiring | `settings`, `runtime`, `language`, `language_en` | Injected settings, port installation, language packs |
| Errors and events | `errors`, `events` | `TasksmithError` base class, action events |

### State transitions

| From | To |
|------|----|
| `READY` | `RUNNING`, `WAITING_HUMAN`, `REVIEW`, `DONE`, `BLOCKED`, `CANCELLED` |
| `RUNNING` | `REVIEW`, `BLOCKED` |
| `WAITING_HUMAN` | `READY`, `REVIEW`, `DONE`, `BLOCKED`, `CANCELLED` |
| `REVIEW` | `READY`, `REVIEW`, `DONE`, `BLOCKED`, `CANCELLED` |
| `BLOCKED` | `READY`, `DONE`, `BLOCKED`, `CANCELLED` |
| `DONE` | `READY`, `REVIEW` |
| `CANCELLED` | `READY` |

`transition_task` refuses any other change with `INVALID_STATE`. Only the code that ends a run (`finish_running_task`) may also move `RUNNING` to `DONE` and `DONE` to `BLOCKED`. Every move to `READY` runs the design gate (`check_design_doc`); with violations the task goes to `REVIEW` and the violations are listed in a comment. `DONE` and `CANCELLED` also mark the task completed in the store and roll up its parent; the state line and `completed` go out in one `update_task` call, and a move out of `DONE` or `CANCELLED` (including `DONE` to `BLOCKED`) clears `completed` in the same call.

### Order of one tick

1. Classify the incomplete tasks (`reconcile`). The later steps use this result.
2. Assign sections to tasks without one (`--max-section`).
3. Adopt completions and reopenings made in the store (`--max-adopt`).
4. Apply again a stored result whose `finish` step failed (`GhdagExecutor`), and move `RUNNING` AI nodes whose job failed to `BLOCKED`.
5. Remind waiting humans.
6. Move `RUNNING` parents without a job of their own whose direct subtasks are all `DONE` and completed to `DONE`.
7. Run the design gate on `READY` nodes, and hold nodes whose `not_before` (for AI nodes also `start_on`) has not been reached.
8. Probe EXTERNAL nodes that are due (`--max-external`).
9. Move `REVIEW` AI nodes to `READY` when nothing needs an answer and no review was requested.
10. Send review requests (`--max-review`), then the daily digest.
11. Send one human request, unless `--max-human` tasks are already waiting or `request_channel_id` is not set.
12. Submit one AI node, unless `--max` nodes are already running.
13. Roll parent due dates up from their subtasks (`--max-rollup`). A tick that picks an AI node in step 12 ends before this step.

During `quiet_hours`, steps 10 and 11 are skipped, and step 8 probes only nodes with `check_in_quiet: yes`. Without an installed human channel (and without `--dry-run`), steps 5, 8, 10 and 11 are skipped. The reasons are in the `message` of the result.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `error[CLI_USAGE]: --root is required` (exit 2) | Pass `--root DIR` before the command |
| `error[CLI_USAGE]: --route is required for tick` (exit 2) | Pass `--route ENGINE[:MODEL]` to `tick` |
| `error[REMOVED_ENV]: TASKSMITH_ROOT is no longer supported; ...` (exit 2) | Unset `TASKSMITH_ROOT` and pass `--root DIR` |
| `tasksmith.runtime.NotConfiguredError: tasksmith TaskStore is not set; call tasksmith.runtime.set_task_store(...)` | Call `set_task_store(...)` before using the library |
| `tasksmith.runtime.NotConfiguredError: tasksmith Settings is not set; call tasksmith.settings.set_settings(...) first.` | Call `set_settings(Settings(...))` before using the library, or pass `--root` on the CLI |
| `error[CLI_USAGE]: section requires --sections-file when using --root` (exit 2) | Pass `--sections-file FILE` to `section` |

## Versioning

The version is in `pyproject.toml` and released as git tags (see the badge and `git checkout <tag>` in [Install](#install)). Incompatible changes are marked `BREAKING:` in [CHANGELOG.md](CHANGELOG.md). The test policy is in [TESTING.md](TESTING.md).

## License

MIT; see [LICENSE](LICENSE). Report security issues as described in [SECURITY.md](SECURITY.md).
