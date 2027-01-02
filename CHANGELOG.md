# Changelog

Incompatible changes are recorded under the relevant version heading with a `BREAKING:` prefix on the bullet line.

## Unreleased

### Added

- `flow` field (`dag` or `personal`) for `add --set`, `update --set`, intake items, `tasksmith_create` and `tasksmith_update`, so a `HUMAN` task can be a node of a task graph. Without it the default stays `personal` for `HUMAN` and `dag` otherwise. `EXTERNAL` tasks keep `flow: dag`.

### Changed

- `show` and `update` results now include `flow`. In one update an explicit `flow` wins over the flow derived from `owner`.

## [0.16.2] - 2027-01-02

### Changed

- BREAKING: `tasksmith.body.build_controlled_notes`, `update_meta_field` and `set_start_on` check the values of the keys `state`, `owner`, `flow`, `executor`, `start_on` and `not_before` and raise `InvalidValueError` (with a hint) for a bad one. Other keys are written unchanged.
- BREAKING: `GhdagExecutor` and `GhdagThinker` check every route entry when built: it must be an `(engine, model)` pair of strings (the model may be `""`) and the engine must be registered with ghdag (`ghdag.llm.ENGINE_SPECS`). Write `(engine, model)` tuples and register custom engines with ghdag (`engine_modules` or `register_engine`) first. A bad entry raises `InvalidValueError` with a hint.
- BREAKING: `Settings` refuses a non-callable `executor_exists`, `executor_kinds` or `probes` that is not a mapping, a value of `executor_kinds` that is not an `ExecutorKind`, and a non-callable value of `probes`; `ExecutorKind` refuses a non-callable `exists` or `names`. Pass callables and `ExecutorKind` objects (`names=None` stays valid).
- BREAKING: `TasksmithEvent` refuses a `kind` that is not in `EVENT_KINDS` with `InvalidValueError`. Use one of those words.
- `serialize_sections` escapes a line of a section text that would read as a section heading.
- The digest state warnings (read failed, parse failed, type invalid), the quota state warning and the unreadable-job-status, unreadable EXTERNAL field and AI actor name warnings now say what to do next. Levels and behavior are unchanged.

### Fixed

- A local task file that is valid JSON of the wrong shape (not an object, or a known key with the wrong type) is reported as `STORE_CORRUPT` with the file path and key, instead of `INTERNAL`.
- `record_human_reply` with `revise` reports the state the task was stored in (it can be `REVIEW` when judgments are open), in the result, the event and the metrics record.
- `linkify_text` no longer wraps a bare scheme such as `http://.` in a link.
- The failed-job sweep reports `failed_job gid=...: could not read job status (...)` when the executor cannot read the status of a RUNNING task; the task stays RUNNING and the sweep goes on with the next task.
- Unreadable `check_at` / `check_window` of an EXTERNAL task are reported with the field, the raw value and the accepted form, in the design document gate, on later ticks while the task is in REVIEW, and when a probe is skipped.
- A failed AI actor name lookup is reported with its cause (`AsanaTaskStore.ai_actor_error`) as an extra reconcile warning; the lookup is retried on the next call.
- `aggregate_metrics` logs a warning naming the fields with non-numeric values; they still count as 0.
- `record_human_reply` reads only the last fenced block of the interpreted reply; an example block before the answer is ignored, and a broken or unclosed last block is reported as `human_reply.json_missing` instead of falling back to an earlier block.
- human: read only the last fenced block of the interpreted reply
- tick: pass list to flatten_incomplete_tasks
- warnings: add next step to digest and quota state warnings
- lint: wrap long quota state warning

### Added

- tick: report unreadable job status, EXTERNAL fields and metrics values
- asana: report cause when AI actor name lookup fails

### Added

- `reconcile` lists a fixed-format task whose `owner` or `state` is not a known value as `unmanaged`, even with a pending dependency, and adds one warning line with the fix. `tick` passes the lines on in its messages and `warnings`; the `reconcile` text output prints them as `warning:` lines.
- Each row of `list` (CLI JSON, text and the MCP tool) has a `problem` key with the same text, or `null`.
- New schema `human-reply` (`tasksmith schema show human-reply`) describes the JSON object a `Thinker` returns to `record_human_reply`; its examples pass `collect_human_reply_violations`. The decision and key names are shared constants in `tasksmith.model`.
- `tasksmith.external.new_external_body`, `tasksmith.external.parse_check_params`, `tasksmith.body.parse_state` and `tasksmith.body.task_state` are now listed in the public API table and have full docstrings.
- `tasksmith.settings.load_settings_file` and `settings_from_mapping` build a checked `Settings` from a JSON settings file or a decoded mapping without installing it; unknown keys and bad values raise `InvalidSettingsError`. New public names `SETTINGS_FILE_KEYS` and `HHMM_PATTERN`, new schema `settings` (`tasksmith schema show settings`), and `InvalidSettingsError` from `Settings(...)` now carries a `hint`.
- `tasksmith.runtime.set_event_sink` installs an `EventSink` once, and `tasksmith.runtime.event_sink` returns it. `tick`, `finish-node`, `request-human` and `record-human-reply` send events to it when no `event_sink=` keyword is given, including through `tasksmith.cli.main` and the MCP tools.
- `tasksmith.mcp.serve(stdin, stdout, *, extra_instructions=None)` appends the given text to the bundled `initialize` instructions after a blank line.

## [0.16.0] - 2026-12-29

### Added

- Each `failed` entry of `intake`, `add` and `tasksmith_create` now carries `code` and `hint` next to `text` and `error`: field checks pass on their code and hint, an unknown item key lists close matches or the accepted keys, and the other item errors say how to fix the item. `text` and `error` are unchanged.
- New skill `tasksmith-mcp` (`tasksmith/skills/tasksmith-mcp/SKILL.md`, shipped in the wheel and the sdist) with the full guidance for MCP clients: read before a change, what belongs in a task, how to create one, what not to do and how to proceed after an error. The README and `llms.txt` name it.
- New global flag `--permission NAME` (a name from `ghdag.llm.PERMISSIONS`) sets the permission of the `llm` step. The RUNNING comment and the `enqueued` tick message show the permission name, and BLOCKED comments of a failed job or a result without status marker add a line with the name and how to allow writing. `finish_node` takes an optional `permission` keyword for that line.
- New commands `tasksmith schema list` and `tasksmith schema show NAME` print bundled JSON Schemas (draft 2020-12) for the sections file (`sections`) and the intake items file (`intake-items`). They work without `--root`. The `tasksmith_create` tool output is unchanged.
- New public name `tasksmith.transition.InvalidValueError` (code `INVALID_VALUE`, subclass of `TasksmithError` and `ValueError`), raised by `tasksmith.ops` for a wrong `list` status or sort, an `update` without changes, a task without a body and unusable `comment` text, and by `validate_subtask_row`. Each case carries its own hint; the `comment` hint no longer depends on the command name in the CLI and MCP layer.
- New public names `tasksmith.fields.FieldValueError` and `tasksmith.external.ExternalValueError` (code `INVALID_VALUE`, subclasses of `TasksmithError` and `ValueError`), raised for wrong field and external-task values.
- New public name `tasksmith.intake.IntakeInputError` (code `INVALID_VALUE`, subclass of `TasksmithError` and `ValueError`), raised for a malformed due date, a broken `intake-seen.jsonl` line, and bad `mark_seen` / `register_items` arguments.
- New public name `tasksmith.runtime.RequestChannelNotConfiguredError` (code `NOT_CONFIGURED`, subclass of `NotConfiguredError` and `ValueError`), raised by `request_human` and `request_review` when `Settings.request_channel_id` is not set.
- fields: add field-specific hints to wrong field and external values
- errors: raise InvalidValueError and InvalidTaskStateError from ops and transition with hints
- errors: raise InvalidValueError and NotConfiguredError from tick and human with hints
- errors: raise coded errors with hints from the remaining modules
- schemas: add schema list and schema show commands for input file schemas
- language: reject empty word lists and strings in validate_pack
- execution: default to readonly_observe and show the permission in comments
- mcp: ship the tasksmith-mcp skill and shorten server instructions
- ops: add hints to external add argument errors
- intake: add code and hint to failed entries
- ops: reject invalid due_before and owner in list

### Fixed

- `GhdagExecutor.submit` and `GhdagThinker.ask` create the queue directory (with parents) before they enqueue, so the first AI `tick` and `record-human-reply` no longer fail with `FileNotFoundError` when `<root>/jobs` (or `--queue-dir`) does not exist.
- cli: reject removed TASKSMITH_ROOT in fields and detect private module attributes
- store: report damaged comment, sections and pending entries with their own errors
- cli: mark _cli_usage as NoReturn
- language: narrow word list type in _example for mypy
- issuesmith: launch pytest like CI and collect all tests before affected run
- execution: create the queue directory before enqueueing

### Changed

- BREAKING: `list` (`tasksmith list`, `tasksmith_list`, `ops.list_tasks`) now checks `due_before` and `owner` and raises `INVALID_VALUE` with a hint for a `due_before` that is not a `YYYY-MM-DD` calendar date (such as `tomorrow`, `12/31` or `2026-02-30`) and for an `owner` other than `AI`, `HUMAN` or `EXTERNAL`; before, such a call returned a wrong, often empty, list. Migration: pass `due_before` as `YYYY-MM-DD` and `owner` as `AI`, `HUMAN` or `EXTERNAL`.
- The argument errors of `external add` (`at` and `in_minutes` both or neither, `at` with seconds, negative `in_minutes`, `check_max` below 1, and a problem in the generated body) now carry a hint, so MCP clients get `error.hint` and the CLI shows it instead of the generic help hint. The messages `--at must not include seconds` and `--in must be non-negative` now read `at must not include seconds` and `in_minutes must be non-negative`, because MCP and Python callers use the keys, not the flags.
- The `YYYY-MM-DD` pattern now lives in `tasksmith._dates`, and the timestamp parsers rely on `datetime.fromisoformat` to read a trailing `Z` instead of replacing it with `+00:00`.
- Removed nine unused keys from the built-in English language pack: messages `elaborate.audit_detail` and `judgment_replace.decided_plain`, and violations `design.engine_error`, `design.json_missing`, `design_doc.content.executor_invalid`, `elaborate.acceptance_criteria`, `elaborate.deliverables`, `elaborate.executor_missing` and `elaborate.procedure`. Custom language packs may drop them; packs that keep them still pass `validate_pack` / `set_language` without a change. The event kinds `elaborated` and `template_created` are removed from `EventKind` and `EVENT_KINDS`; they were never emitted, so no sink receives a different event.
- The MCP server `initialize` instructions are shortened to 4 lines: they keep the safety rules and name the `tasksmith-mcp` skill with its absolute path in the installed package.
- The public promise is now limited to the names in the `## Public API` table of `README.md`; any other module or name is internal and may change between versions, even when it is in a module's `__all__`. These 23 names left the table (and the `llms.txt` list) but stay in `__all__` and importable: `tasksmith.body` (`new_controlled_notes`, `remove_meta_field`, `replace_editable_sections`), `tasksmith.events` (`EVENT_KINDS`, `first_line`), `tasksmith.external` (`BUILTIN_PROBES`, `new_external_body`, `parse_check_params`, `resolve_probe`), `tasksmith.intake` (`parse_due_on`, `result_payload`, `seen_lock`), `tasksmith.model` (`FLOW_DAG`, `FLOW_PERSONAL`), `tasksmith.runtime` (`reject_root_env`), `tasksmith.sections` (`ALLOWED_KEYS`, `ALLOWED_TOP_LEVEL_KEYS`), `tasksmith.settings` (`local_today`, `local_tz`, `parse_hhmm`), `tasksmith.transition` (`RollupResult`, `finish_running_task`, `rollup_parent_of_task`). The table gained a `tasksmith.fields` row with `FieldValueError`, and the `INVALID_VALUE` row now names `tasksmith.transition.InvalidValueError`.
- `FileChannel` now replaces request and announcement files atomically, so a crash during a write no longer truncates earlier messages. Like other files written with `atomic_write_text`, they are now created with owner-only permissions (`0o600`). The internal `tasksmith._filelock.file_lock` now delegates to `ghdag.io.file_lock`, and the minimum ghdag is now 0.169.0.
- BREAKING: `GhdagExecutor` now runs the `llm` step with `readonly_observe` by default instead of `dangerous_full_access`, so the CLI no longer gives runs write access. Migration: pass `permission="dangerous_full_access"` in code, or `--permission dangerous_full_access` on the CLI.
- BREAKING: `validate_pack` (and so `set_language`) now rejects empty language-pack values, so a pack can no longer switch a check off: every `word_lists` entry must be a non-empty list or tuple of non-empty strings, and every `messages`, `violations` and `prompts` value must be a non-empty string. Each problem is reported as `<field>.<key> is empty; for example: ...`. Migration: fill every empty word list or string with at least one entry in the target language, and pass word lists as tuples or lists instead of bare strings.
- `seen_lock` now lives in `tasksmith._filelock` and `task_state` in `tasksmith.body`. Both are still importable from `tasksmith.intake` and `tasksmith.ops`. A new import-linter contract keeps `tasksmith.pending` and `tasksmith.intake` from importing `tasksmith.ops`, `tasksmith.human` and `tasksmith.tick`.
- `execution_id` and `emit_event` now live in `tasksmith.events`, `append_metrics` in the new module `tasksmith.metrics`, and `clear_review_request` in `tasksmith.pending`. They are still importable from `tasksmith.tick` and `tasksmith.human`. A new import-linter `layers` contract fixes the order `tick`, `human`, `ops`, `intake`/`pending`, `transition`.
- A task body that is not in the `tasksmith/v1` format now raises `InvalidTaskStateError` (code `INVALID_STATE` unchanged) with the message `Task body is not in the tasksmith/v1 body format.` and a hint naming `tasksmith show <task id>` and the "Control metadata" section of the README.
- `validate_pack` no longer names an old key for `reconcile.warning.ai_actor_unknown`: a pack with only the old key now gets the plain `missing messages.reconcile.warning.ai_actor_unknown` line.
- `tasksmith.events.utc_now_iso` accepts an optional datetime and converts it to UTC; without an argument it returns the current time as before.
- `InvalidValueError` now lives in `tasksmith.errors` (`tasksmith.transition.InvalidValueError` is the same class). Bad tag names, unformatted bodies, non-`HH:MM` times, language packs, executor/thinker routes and subtask orders raise it with a hint for each case. `_load_sections_file` problems (missing or unreadable file, invalid config) are reported as `CLI_USAGE` with their own hint. Package-internal consistency checks raise `TasksmithError` (`INTERNAL`) with a hint to report the bug.
- BREAKING: `settings()`, `thinker()` and `executor()` with nothing installed now raise `NotConfiguredError` (`NOT_CONFIGURED`, hint names the setter) instead of a plain `RuntimeError` reported as `INTERNAL`. Migration: catch `NotConfiguredError` or `RuntimeError` (it is still a `RuntimeError`); callers that matched `INTERNAL` match `NOT_CONFIGURED`.
- BREAKING: a plain `ValueError` reaching the CLI or MCP layer is now reported as `INTERNAL` instead of `INVALID_VALUE` with the generic `tasksmith fields` hint. Migration: raise `tasksmith.errors.InvalidValueError` (still a `ValueError`) instead of `ValueError` in custom stores, probes or channels so the CLI/MCP shows `INVALID_VALUE` with your hint.
- `tick`, `finish-node`, `request-human`, `request-review` and `record-human-reply` now raise `InvalidValueError` (`INVALID_VALUE`, still a `ValueError`) with a hint written for each case (negative `--max*` limits, an unformatted body, a missing or unreadable result file, a missing LLM job completion marker, `_andon_id` without `_request_id`, a decisions block in the objective), instead of the generic value-format hint. Codes, messages and exit codes are unchanged. A missing probe now raises `NotConfiguredError` (still a `RuntimeError`) and an idempotency generation overflow carries a hint; the probe comment text is unchanged.
- BREAKING: a missing `Settings.request_channel_id` in `request_human` and `request_review` is now reported as `NOT_CONFIGURED` instead of `INVALID_VALUE`, with a hint to set it. The exception is still a `ValueError`. Migration: CLI and MCP callers that matched `INVALID_VALUE` for this case match `NOT_CONFIGURED`. Message and exit code `1` are unchanged.
- BREAKING: a missing human channel in `request_human` and `request_review` is now reported as `NOT_CONFIGURED` instead of `INTERNAL`, and the CLI message no longer has the `RuntimeError: ` prefix. The exception is `NotConfiguredError`, still a `RuntimeError`. Migration: callers that matched `INTERNAL` or the `RuntimeError: ` prefix match `NOT_CONFIGURED` and the bare message `human channel is not installed`. Exit code `1` is unchanged.

- BREAKING: `transition_task` and `finish_running_task` now raise `InvalidTaskStateError` (`INVALID_STATE`, `details.gid`, `tasksmith show` hint) for a disallowed transition, a missing `state:` line, a task without a body and a body not in the fixed Control Plane format, instead of a plain `ValueError` reported as `INVALID_VALUE`. Migration: CLI and MCP callers that matched `INVALID_VALUE` for these cases match `INVALID_STATE`. Messages and exit codes are unchanged.
- Wrong field values (`owner`, `not_before`, `depends_on`, `location`, `executor`, `tags`, sections, `check_at`, `check_window` and the rest) now carry a hint that names what the field expects, instead of the generic value-format hint; `external add` keeps that hint for a wrong `--at`. Error codes, messages and exit codes are unchanged.
- BREAKING: a damaged comment file (`<id>.stories.jsonl`, a line that is not a JSON object, or a file that is not UTF-8) now raises `TaskDataCorruptError` (`STORE_CORRUPT`) from `get_task_stories`, with `details.gid`, `details.path` and `details.line` (not for bad UTF-8), instead of a plain `ValueError` reported as `INVALID_VALUE`. Migration: callers that matched `INVALID_VALUE` for this case match `STORE_CORRUPT`; exit codes are unchanged.
- BREAKING: a sections file with a wrongly typed `default`, `id`, `gid`, `name`, `project_gid` or `keywords` item is now reported as `sections.type_error` (`SECTIONS_INVALID`, exit `2`), instead of being converted with `bool()` / `str()`. Migration: write `default` as a boolean and the other values as strings.
- BREAKING: `tasksmith.pending.lookup` and `find_by_loop_id` now raise `PendingStateError` (`PENDING_STATE`, `details.path`, `details.key`, `details.reason`) for a damaged entry in `pending.json` instead of returning `None` or skipping it; `lookup` still returns `None` for an absent key. Migration: fix or remove the named entry (`unregister` removes it).
- `fields` now rejects a set `TASKSMITH_ROOT` with `error[REMOVED_ENV]` and exit `2`, the same as the other commands.
- BREAKING: removed `tasksmith.asana.api.search_tasks` and `tasksmith.sections.evaluate_classification`; nothing in the package used them. Migration: callers of `evaluate_classification` count the results of `classify_section` themselves; callers of `search_tasks` list tasks with `list_project_tasks` and filter by name, or call the Asana search endpoint through their own client.
- `done`, `cancel`, `reopen` and `approve` in `tasksmith.ops` now raise `tasksmith.transition.InvalidTaskStateError` (code `INVALID_STATE`, still a `ValueError`) where they refuse a task, instead of a plain `ValueError`. CLI and MCP output (code, message, hint, `details.gid`, exit code) is unchanged.
- Removed `tasksmith.body.EDITABLE_SECTIONS`; an earlier release already noted that this name is not public API and may disappear. Other unused private helpers were removed too. Behavior does not change.
- The duplicated store check for removed keyword arguments and the duplicated CLI argument builders of `done`, `cancel`, `approve`, `recover` and `request-human` are merged into shared helpers. No behavior change.
- Intake errors now carry a specific hint (the expected date form, the ledger file and line, or the argument to fix) instead of the generic value-format hint. Error code, exit code and messages are unchanged.
- The due-date check of `record-human-reply` now judges "today" in `Settings.timezone` instead of the machine time zone.
- `intake` without `--json` prints one `failed: <text> <reason>` line per failed item on stderr (`(no text)` when the item has no text); stdout and exit codes are unchanged.
- A non-UTF-8 `--sections-file` now names the file, and the hint says to pass a UTF-8 JSON object with a `sections` list; error code `CLI_USAGE` and exit `2` are unchanged.
- BREAKING: a non-UTF-8 `intake --items` file is now `CLI_USAGE` with exit code `2` and a message that names the file, instead of `INVALID_VALUE` with exit code `1`. Migration: callers that matched `INVALID_VALUE` or exit code `1` for this case match `CLI_USAGE` / exit code `2`.
- When `recover` cannot recover a task, stderr now shows `error[INVALID_STATE]: <message>` with a `hint:` line naming `tasksmith show`, and the exit code stays `1`. The `message` value in `recover --json` and `RecoverResult.message` no longer start with `error: `. Custom language packs may drop the `error: ` prefix from the three `recover.error_*` texts.
- When the `intake --items` file or the `--sections-file` file is not valid JSON, the `CLI_USAGE` error message now names the file path with the parser line and column, and the hint says which JSON shape is expected. The error code and exit code (`2`) are unchanged.
- BREAKING: a local task file that is not valid JSON now raises `tasksmith.store.TaskDataCorruptError` (`STORE_CORRUPT`, subclass of `TaskStoreError` and `ValueError`), and the message names the file. Before, it was reported as `INVALID_VALUE`. Migration: CLI and MCP callers that matched on `INVALID_VALUE` for this case match on `STORE_CORRUPT`. Exit codes are unchanged.
- BREAKING: `finish-node`, `request-human` and `record-human-reply` now report a task in the wrong state (not RUNNING, owner not HUMAN, not READY, not WAITING_HUMAN or REVIEW, or a `ref` that does not match the task) as `INVALID_STATE` with a `tasksmith show` hint and `details.gid`, raised as `tasksmith.transition.InvalidTaskStateError` (subclass of `TasksmithError` and `ValueError`). Before, it was reported as `INVALID_VALUE`. Migration: CLI and MCP callers that matched on `INVALID_VALUE` for these cases match on `INVALID_STATE`. A body not in the fixed format and a missing result file stay `INVALID_VALUE`. Exit codes are unchanged.
- BREAKING: a leftover `TASKSMITH_ROOT` now prints `error[REMOVED_ENV]` with a hint to unset the variable and pass `--root DIR`, instead of `error[CLI_USAGE]`; the exit code `2` is unchanged. MCP reports `REMOVED_ENV` and `NOT_CONFIGURED` (no task store or human channel installed) instead of `INTERNAL`. The runtime errors are now `tasksmith.runtime.RemovedEnvError` / `NotConfiguredError` (still `RuntimeError`, messages unchanged). Migration: callers that matched `CLI_USAGE` or `INTERNAL` for these cases match the new codes.
- The `hint:` line of a usage error with no command now names a command only when the first non-option word is a registered command, and otherwise falls back to `run 'tasksmith --help'` (for example `tasksmith --root /some/dir bogus`). Error code and exit code are unchanged.
- Removed the unused language-pack keys with the prefixes `decompose.`, `create_spec.`, `reflow.`, `reconcile.markdown.` and `events.elaborate.` from `tasksmith.language_en.EN`. Custom language packs may drop these keys; packs that keep them still pass `validate_pack`.
- The minimum ghdag version is now 0.168.0 (`ghdag>=0.168.0`); earlier versions send `structuredContent` for array tool results, which the MCP server tests reject.
- README: `reconcile --json` converts the reconcile field `task_gid` to `gid` (`tasksmith.cli.result_to_dict`); `tick --json` and `recover --json` still use `task_gid` on the top-level object. Documentation only; no behavior change.
- README: when a custom language pack lacks a renamed key but still has its old name, the `validate_pack` diagnostic line names both keys. Documentation only; no behavior change.
- readme: reorder sections into configuration, CLI, API and extending
- readme: rewrite intro, install and quick start as a runnable walkthrough
- readme: dedupe concepts, control metadata and configuration, and document precedence
- readme: merge external control metadata rows
- readme: restore check_every and check_max row, drop duplicate check_window row
- readme: rewrite CLI and MCP server sections from the code
- readme: rewrite Public API intro and errors and exit codes sections
- readme: add architecture, troubleshooting, versioning and license; rebuild llms.txt from the README
- errors: neutral names, shared unformatted-body error, utc_now_iso takes a time
- layers: move seen_lock to _filelock and task_state to body, add import contract
- layers: move shared helpers down and add layers import contract
- io: use ghdag atomic_write_text and file_lock
- api: narrow the README Public API table to user-facing names
- language: remove unused language-pack keys and event kinds
- dates: let fromisoformat read a trailing Z in timestamp parsers
- dates: share one DATE_RE and drop manual Z replacement
- readme: describe review_daily_cap and _review_requested accurately
- readme: describe digest_at as the earliest time for the daily digest
- readme: describe replies, reminders, store changes, transitions and tick order

## 0.15.0 - 2026-12-25

### Changed

- The digest state, pending state, task, and counter files are written with `ghdag.io.atomic_write_text`. The file contents do not change. Temporary files are now named `.<name>.*.tmp`. Digest and pending writes now also call `fsync`.
- The MCP server now runs on `ghdag.mcp.McpServer`; tasksmith keeps only the tool definitions, tool bodies and instructions. Every `tools/call` result now also carries `structuredContent`. BREAKING: for a failed tool call (`isError: true`), `content[0].text` is now `error[<code>]: <message>` (plus `\nhint: <hint>`) instead of the JSON error object. Migration: read the error object `{"error": {...}}` from `structuredContent` instead of parsing `content[0].text`; for `tasksmith_create` with failed items, read the created / skipped / failed payload from `structuredContent`.
- BREAKING: tasksmith no longer reads the control metadata key `_andon_id` or an open decisions block inside the objective; the decisions are read only from the `Open decisions` section. The new gate rule `design_doc.judgment_in_objective` reports a decisions block in the objective. Migration: Custom language packs must add the violation keys `design_doc.judgment_in_objective` and `design_doc.judgment_in_objective.detail` (a pack without them is rejected by `set_language`; extra keys were always accepted, so a pack can carry them before upgrading). In stored tasks, rename `_andon_id` to `_request_id` for tasks that wait for a human, and move any decisions block from the objective to the `Open decisions` section; until then `tick` sends such tasks to `REVIEW` and `record-human-reply` fails with an error naming the old shape.
- tasksmith imports `extract_uuid`, `QUEUE_FILE_RE` and `build_permission_flags` from the ghdag packages `ghdag.io` and `ghdag.pipeline`. The minimum ghdag version is now 0.167.0 (`ghdag>=0.167.0`).
- BREAKING: the language-pack message key `reconcile.warning.secretary_token_missing` is renamed to `reconcile.warning.ai_actor_unknown`, and its English text now starts with `ai_actor_unknown:` instead of `secretary_token_missing:`. Migration: Add `reconcile.warning.ai_actor_unknown` to custom language packs (the old key may stay until every deployment has upgraded). Callers that match the warning text on the `secretary_token_missing:` prefix match on `ai_actor_unknown:` instead.
- BREAKING: `cfg` is removed from `tasksmith.human.request_review_batch` and `tasksmith.human.post_review_digest`, and `assign_owner` is removed from `TaskStore.create_task` / `create_subtask`, `LocalTaskStore` and `AsanaTaskStore`; passing either raises `TypeError`. Migration: Stop passing `cfg`; configure through `Settings`. Stop passing or forwarding `assign_owner`; a store that assigns people reads `owner:` from the body it receives.
- The minimum ghdag version is now 0.166.0 (`ghdag>=0.166.0`); earlier versions lack `ghdag.core.command`, which the tests import.
- BREAKING: 26 names are no longer public API: `tasksmith.body`: `EDITABLE_SECTIONS`, `parse_state`, `section_items`, `serialize_sections`; `tasksmith.external`: `external_violations`, `format_check_at`, `in_window`, `next_window_start`; `tasksmith.gates`: `AC_MAX_COUNT`, `AC_MIN_COUNT`, `format_violations_comment`; `tasksmith.human`: `RequestReviewResult`, `build_review_request_text`, `build_human_request_text`, `collect_human_reply_violations`, `parse_judgment_choices`, `post_review_digest`, `remind_waiting_humans`, `request_review`; `tasksmith.tick`: `format_metrics_text`, `section_counts`; `tasksmith.transition`: `has_pipeline_status_line`, `parse_pipeline_status`, `plan_parent_due`, `rollup_parent_due`, `validate_subtask_row`. Migration: These names are no longer public API. They remain importable in this release but may change or disappear without notice. Use the CLI commands or the remaining public functions (`check_design_doc`, `request_human`, `record_human_reply`, `tick`, `finish_node`, `transition_task`, `pipeline_status_comment`) instead.
- An enqueue reply without a UUID in `GhdagExecutor.submit` and `GhdagThinker.ask` now raises `tasksmith.execution.EngineFailed` (`ENGINE_FAILED`) instead of `KeyError` or `IndexError`.
- The `hint:` line of a usage error with no command now skips the values of the global options `--root`, `--queue-dir`, `--route` and `--timezone`, and falls back to `run 'tasksmith --help'` when the first token is not a command-like word (for example `tasksmith --root /some/dir bogus` hints `run 'tasksmith bogus --help'`). Exit codes are unchanged.
- BREAKING: sections files with unknown top-level keys or a wrongly typed `version`, `keywords` or `patterns` are now rejected with `SECTIONS_UNKNOWN_KEY` / `SECTIONS_INVALID` (exit `2`, all violations listed in `details.violations`) instead of being accepted or reported as `CLI_USAGE`. Migration: remove unknown keys and make `version` an integer and `keywords` / `patterns` lists in the sections file. New public names `tasksmith.sections.ALLOWED_KEYS` and `ALLOWED_TOP_LEVEL_KEYS`.

## 0.14.0 - 2026-12-24

### Changed

- BREAKING: corrupt or non-object `pending.json` now raises `tasksmith.pending.PendingStateError` (`PENDING_STATE`) instead of logging to stderr and treating the map as empty; the file is not overwritten until it is fixed. Migration: fix or delete the corrupt pending.json; catch tasksmith.pending.PendingStateError (code PENDING_STATE) where the empty-map fallback was relied on.
- BREAKING: the engine quota check now raises `tasksmith.execution.QuotaSetupError` (code `QUOTA_SETUP`) when `ghdag.quota.QuotaGate` cannot be imported or has no `snapshot`, logs a WARNING when the quota state cannot be read, and no longer hides other exceptions. Migration: install a ghdag version that provides ghdag.quota.QuotaGate.snapshot (the declared lower bound does), or handle tasksmith.execution.QuotaSetupError (code QUOTA_SETUP).
- BREAKING: `Settings(...)` now checks `timezone`, `remind_after_hours`, `remind_max_count`, `review_daily_cap`, `quiet_hours` and `digest_at` at construction and raises `InvalidSettingsError` for values it used to accept (unknown zone, integers below their bound or non-integers, `quiet_hours` that is not two `HH:MM` strings, `digest_at` not in `HH:MM`). The `executor_kinds` and `probes` checks raise the same error. The silent fallbacks for a malformed `quiet_hours` (quiet hours off, 08:00 cap-day boundary) and `digest_at` (digest posted at any time) are removed. Migration: correct the listed settings values before upgrading; catch tasksmith.settings.InvalidSettingsError where settings come from user input.
- BREAKING: Asana errors now reach the CLI and MCP server as `ASANA_ERROR`, `ASANA_CONFIG`, `ASANA_API` or `ASANA_RATE_LIMIT` instead of `STORE_ERROR`, and engine errors as `ENGINE_UNAVAILABLE` or `ENGINE_FAILED` instead of `INTERNAL`. Exit codes are unchanged. Migration: callers that match on STORE_ERROR or INTERNAL error codes match on the new codes; exit codes are unchanged.
- `finish_node` now reads the `PIPELINE_STATUS:` marker through `tasksmith.transition.parse_pipeline_status` (new keyword `accept`). The value must be on the marker line: a `DONE` or `BLOCKED` value on the line after `PIPELINE_STATUS:` is no longer accepted, and such a run ends BLOCKED with the missing-marker reason.
- File locks use advisory `flock` instead of create-exclusive lock files: a process that dies while holding a lock no longer blocks later writers, and lock files remain on disk after release (paths and timeout errors are unchanged).
- Unreadable or malformed `digest.json` and skipped lines in `metrics.jsonl` now emit a single WARNING log each (loggers `tasksmith.human` and `tasksmith.tick`) with the path and counts or reason.
- `request_channel_id is not set` errors no longer name a deployment config file; `list --executor` help and the MCP `tasksmith_list` `executor` description use `skill:demo` as the example.
- An AI task that `tick` moves from REVIEW to READY by auto approval can now start in the same tick. It passes the same design-doc gate, start date / `not_before` checks and `max_running` cap as other READY tasks, after the tasks that were already READY.
- New public names `tasksmith.external.ProbeStatus`, `tasksmith.model.FlowType` and `tasksmith.reconcile.ReconcileCategory` (`str` enums). `ProbeResult.status` now holds a `ProbeStatus` member and `ReconcileNode.category` / `flow_type` hold `ReconcileCategory` / `FlowType | None`; constructing `ProbeResult` with an unknown status or `ReconcileNode` with an unknown category now raises `ValueError`. Nodes whose `flow` metadata holds a value other than `dag` or `personal` now report `"flow_type": "personal"` instead of the raw value.
- New public names `tasksmith.tick.TickStatus`, `SectionOutcome`, `FinishNodeStatus` and `RecoverStatus`. `TickResult.status`, `SectionAssignment.outcome`, `FinishNodeResult.status` and `RecoverResult.status` now hold members of these enums; they subclass `str`, so existing string comparisons keep working. Constructing one of these result classes with an unknown value now raises `ValueError`. CLI text and JSON output are unchanged.
- In-package helpers shared between modules were renamed without the leading underscore and exported through each owner module's `__all__`. There is no behavior change and no public API change.
- CI and Release workflows declare top-level `permissions: contents: read`; only the `release` job keeps `contents: write`.
- CI runs mypy on `src/tasksmith`; `tasksmith.body.parse_meta_field` accepts any `Mapping[str, str]` for its sections argument.
- The intake ledger now writes `at` as `YYYY-MM-DDTHH:MM:SSZ` instead of an ISO string with `+00:00` and microseconds; older lines still parse.

### Added

- `GhdagExecutor` accepts optional `permission=` (a `ghdag.core.capabilities.PERMISSIONS` name) for the `llm` step; default remains `dangerous_full_access`.
- New public names `tasksmith.settings.InvalidSettingsError` (code `INVALID_SETTINGS`, subclass of `TasksmithError` and `ValueError`) and `tasksmith.settings.parse_hhmm` (moved from `tasksmith.tick`, which no longer exports it).
- New public name `tasksmith.TasksmithError`: common base class of the library exceptions, with class attribute `code` and instance attributes `message`, `hint` and `details`. `TaskStoreError`, `TaskNotFoundError`, the Asana errors, `EngineUnavailable`, `EngineFailed` and `ExternalInputError` subclass it and keep their current parents.
- New public names `tasksmith.settings.local_tz` (the configured `Settings.timezone` as a `ZoneInfo`) and `tasksmith.body.parse_state` (the `state:` control metadata of a body).
- Public API additions (names already exported through `__all__` and used across the package): `tasksmith.execution.executor_kind`, `tasksmith.execution.parse_executor`, `tasksmith.intake.parse_due_on`, `tasksmith.intake.result_payload`, `tasksmith.intake.seen_lock`, `tasksmith.settings.local_today`, `tasksmith.transition.finish_running_task`, `tasksmith.transition.has_pipeline_status_line`, `tasksmith.transition.parse_pipeline_status`. The CLI and MCP server share error mapping and field-table helpers from the internal `tasksmith.frontend` module.

### Removed

- BREAKING: `ExecutorKind.relaxed_design_doc` is removed; passing `relaxed_design_doc` to `ExecutorKind(...)` raises `TypeError` naming the field. AI tasks of every executor kind now always get acceptance-criteria and deliverable-location design-doc checks. Migration: write tasks that pass the design-doc gates (acceptance criteria and deliverable location) instead of skipping them per kind.
- BREAKING: `TASKSMITH_ROOT` is no longer read for the local store root. If it is set, the CLI raises a usage error (exit `2`), and `tasksmith.runtime.task_store()` / `human_channel()` raise `RuntimeError` when no override is installed. Migration: use `--root DIR` instead of `TASKSMITH_ROOT=DIR`, or call `tasksmith.runtime.set_task_store(LocalTaskStore(Path(DIR)))` in library code. New public function: `tasksmith.runtime.reject_root_env`.

## 0.13.8 - 2026-12-22

- The history of this repository starts at this version; earlier changes are not recorded here. The test suite is being rewritten and is not included yet.
