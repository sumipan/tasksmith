# Changelog

Incompatible changes are recorded under the relevant version heading with a `BREAKING:` prefix on the bullet line.

## Unreleased

- An AI task that `tick` moves from REVIEW to READY by auto approval can now start in the same tick. It passes the same design-doc gate, start date / `not_before` checks and `max_running` cap as other READY tasks, after the tasks that were already READY.
- New public names `tasksmith.external.ProbeStatus`, `tasksmith.model.FlowType` and `tasksmith.reconcile.ReconcileCategory` (`str` enums). `ProbeResult.status` now holds a `ProbeStatus` member and `ReconcileNode.category` / `flow_type` hold `ReconcileCategory` / `FlowType | None`; constructing `ProbeResult` with an unknown status or `ReconcileNode` with an unknown category now raises `ValueError`. Nodes whose `flow` metadata holds a value other than `dag` or `personal` now report `"flow_type": "personal"` instead of the raw value.
- New public names `tasksmith.tick.TickStatus`, `SectionOutcome`, `FinishNodeStatus` and `RecoverStatus`. `TickResult.status`, `SectionAssignment.outcome`, `FinishNodeResult.status` and `RecoverResult.status` now hold members of these enums; they subclass `str`, so existing string comparisons keep working. Constructing one of these result classes with an unknown value now raises `ValueError`. CLI text and JSON output are unchanged.
- New public name `tasksmith.TasksmithError`: common base class of the library exceptions, with class attribute `code` and instance attributes `message`, `hint` and `details`. `TaskStoreError`, `TaskNotFoundError`, the Asana errors, `EngineUnavailable`, `EngineFailed` and `ExternalInputError` subclass it and keep their current parents.
- BREAKING: Asana errors now reach the CLI and MCP server as `ASANA_ERROR`, `ASANA_CONFIG`, `ASANA_API` or `ASANA_RATE_LIMIT` instead of `STORE_ERROR`, and engine errors as `ENGINE_UNAVAILABLE` or `ENGINE_FAILED` instead of `INTERNAL`. Exit codes are unchanged.

- In-package helpers shared between modules were renamed without the leading underscore and exported through each owner module's `__all__`. There is no behavior change and no public API change.
- Public API additions (names already exported through `__all__` and used across the package): `tasksmith.execution.executor_kind`, `tasksmith.execution.parse_executor`, `tasksmith.intake.parse_due_on`, `tasksmith.intake.result_payload`, `tasksmith.intake.seen_lock`, `tasksmith.settings.local_today`, `tasksmith.transition.finish_running_task`, `tasksmith.transition.has_pipeline_status_line`, `tasksmith.transition.parse_pipeline_status`. The CLI and MCP server share error mapping and field-table helpers from the internal `tasksmith.frontend` module.
- `finish_node` now reads the `PIPELINE_STATUS:` marker through `tasksmith.transition.parse_pipeline_status` (new keyword `accept`). The value must be on the marker line: a `DONE` or `BLOCKED` value on the line after `PIPELINE_STATUS:` is no longer accepted, and such a run ends BLOCKED with the missing-marker reason.

## 0.13.8 - 2026-12-22

- The history of this repository starts at this version; earlier changes are not recorded here. The test suite is being rewritten and is not included yet.
