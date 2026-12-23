# Changelog

Incompatible changes are recorded under the relevant version heading with a `BREAKING:` prefix on the bullet line.

## Unreleased

- In-package helpers shared between modules were renamed without the leading underscore and exported through each owner module's `__all__`. There is no behavior change and no public API change.
- Public API additions (names already exported through `__all__` and used across the package): `tasksmith.execution.executor_kind`, `tasksmith.execution.parse_executor`, `tasksmith.intake.parse_due_on`, `tasksmith.intake.result_payload`, `tasksmith.intake.seen_lock`, `tasksmith.settings.local_today`, `tasksmith.transition.finish_running_task`, `tasksmith.transition.has_pipeline_status_line`, `tasksmith.transition.parse_pipeline_status`. The CLI and MCP server share error mapping and field-table helpers from the internal `tasksmith.frontend` module.
- `finish_node` now reads the `PIPELINE_STATUS:` marker through `tasksmith.transition.parse_pipeline_status` (new keyword `accept`). The value must be on the marker line: a `DONE` or `BLOCKED` value on the line after `PIPELINE_STATUS:` is no longer accepted, and such a run ends BLOCKED with the missing-marker reason.

## 0.13.8 - 2026-12-22

- The history of this repository starts at this version; earlier changes are not recorded here. The test suite is being rewritten and is not included yet.
