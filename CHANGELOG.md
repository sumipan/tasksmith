# Changelog

Incompatible changes are recorded under the relevant version heading with a `BREAKING:` prefix on the bullet line.

## Unreleased

### Changed

- BREAKING: the language-pack message key `reconcile.warning.secretary_token_missing` is renamed to `reconcile.warning.ai_actor_unknown`, and its English text now starts with `ai_actor_unknown:` instead of `secretary_token_missing:`. Migration: Add `reconcile.warning.ai_actor_unknown` to custom language packs (the old key may stay until every deployment has upgraded). Callers that match the warning text on the `secretary_token_missing:` prefix match on `ai_actor_unknown:` instead.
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
