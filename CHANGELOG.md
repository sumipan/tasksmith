# Changelog

Incompatible changes are recorded under the relevant version heading with a `BREAKING:` prefix on the bullet line.

## Unreleased

## 0.13.7 - 2026-12-18

### Added

- tick: auto-ready clean AI tasks still in REVIEW
- mcp: expose tasksmith_approve for REVIEW to READY transitions
- cli: add single-task registration command
- operations: drive CLI and MCP entry points from one registry

### Fixed

- logging: align tasksmith log levels with OSS LG1–LG7
- address CP2 review findings (#10210)

## 0.13.6 - 2026-12-17

### Added

- ops: add approve to move REVIEW tasks to READY
- tick: allow max_running=0 to suppress AI enqueue

## 0.13.5 - 2026-12-14

### Added

- fields: gate tick start on not_before datetime meta
- transition: enforce allowed pipeline state transitions
- tick: enforce section lanes on READY paths for HUMAN nodes

### Changed

- deps: raise ghdag minimum to 0.163.4
- readme: align ghdag lower bound with pyproject.toml

### Fixed

- address CP2 review findings (#9772)
- transition: parse PIPELINE_STATUS at line start only (#9810)
- tick: fail finish-node on LLM job errors via read_result
- address CP2 review findings (#9809)
- settings: reject executor_kinds entry for built-in skill (#9811)
- language: remove unused elaborate comment message keys
- address CP2 review findings (#9831)
- tick: block AI nodes when submit returns None without used key
- address CP2 review findings (#9837)
- external: protect built-in probes from host override (#9951)

## 0.13.4 - 2026-12-13

### Added

- fields: add location meta field for intake and update

### Fixed

- execution: use ghdag wait_result and read_result APIs

## 0.13.3 - 2026-12-10

### Fixed

- issuesmith: add junit_family=xunit1 to checks test command

## 0.13.1 - 2026-12-08

### Changed

- testing: add English TESTING.md policy (#8991)

## 0.13.0 - 2026-12-06

### Added

- list: add --overdue filter using Settings timezone today
- mcp: add agent instructions and richer tool responses

## 0.12.2 - 2026-12-06

### Added

- cli: structured errors, fields command, and reconcile gid
- mcp: add stdio MCP server and cli mcp command

### Changed

- readme: document CLI errors, fields, and MCP server

## 0.12.0 - 2026-12-04

### Changed

- docs: align README with Public API, CLI, settings, and on-disk layout
- ci: raise supported Python floor to 3.14
- readme: require Python 3.14 to match pyproject
- readme: align OSS docs with CLI and public API

### Added

- intake: add due_on on intake items and update CLI command
- tasksmith: validate language packs and tighten public ports (#8675)
- cli: unify task fields across intake, update, and show
- cli: per-command parsers, timezone, and section config file

### Fixed

- cli: guard write commands with dry-run, validation, and state checks
- repair: create CLI root in external integration test (#8655)
- repair: reconcile test imports and assert coverage (#8675)
- asana: align AsanaTaskStore with TaskStore contract
- tasksmith: surface failures instead of silent noop (#8656)

## 0.11.1 - 2026-12-02

### Fixed

- issuesmith: declare merge version policy none in checks.yaml
- issuesmith: move version policy to the end of checks.yaml

## 0.11.0 - 2026-12-01

### Added

- BREAKING: execution: let hosts register non-skill executor kinds (`Settings` gains keyword-only fields; positional `Settings(...)` call sites must switch to keywords)

## 0.10.5 - 2026-12-01

### Added

- docs: add agent-oriented llms.txt entry point

## 0.10.4 - 2026-11-29

### Added

- checks: run branch-affected tests in the dev pipeline

## 0.10.3 - 2026-11-29

### Changed

- issuesmith: declare lint, test, and setup in checks.yaml

## 0.10.2 - 2026-11-27

### Changed

- readme: document Asana-backed TaskStore setup

## 0.10.1 - 2026-11-27

### Fixed

- reconcile: surface failure diagnostics when classify raises

## 0.10.0 - 2026-11-27

### Added

- asana: add Asana-backed TaskStore package for OSS consumers

### Fixed

- repair: replace CJK comments in asana html module (#8119)

## 0.9.0 - 2026-11-24

### Added

- intake: track source_id in intake-seen ledger

## 0.8.2 - 2026-11-24

### Added

- external: opt-in quiet checks and silent done probes

## 0.8.1 - 2026-11-22

### Changed

- readme: align with tags, intake, and completed_at API

## 0.8.0 - 2026-11-22

### Added

- BREAKING: tasksmith: replace todo with tags, intake, and completed_at (todo registration removed; use tags and intake APIs instead)

## 0.7.2 - 2026-11-22

### Changed

- deps: declare ghdag as lower bound and install from git in CI

## 0.7.1 - 2026-11-21

### Changed

- readme: document EXTERNAL probes and todo.md

## 0.7.0 - 2026-11-21

### Added

- external: advance READY nodes that wait on external probes

## 0.6.1 - 2026-11-21

### Changed

- deps: pin ghdag to v0.152.2

## 0.6.0 - 2026-11-21

### Added

- todo: add todo.md registration and drift reporting

## 0.5.1 - 2026-11-21

### Changed

- tasksmith: rewrite README and pyproject as coordinator (#7529)

## 0.5.0 - 2026-11-21

### Added

- tasksmith: port human channel, CLI, and local loop (issue #7528)

## 0.4.0 - 2026-11-21

### Added

- core: port orchestration modules from nexus for issue 7527

### Changed

- Implement Issue #7527

### Fixed

- repair: drop out-of-scope conftest; colocate orchestration_env fixture (#7527)

## 0.3.0 - 2026-11-21

### Added

- core: add tasksmith foundation modules for issue 7526

### Fixed

- repair: drop CJK unicode escape from file-path regex (#7526)

## 0.2.3 - 2026-11-20

### Changed

- store: replace notes/html_notes with body on TaskStore

## 0.2.2 - 2026-11-20

### Changed

- store: slim TaskStore protocol and enrich local task views

## 0.2.1 - 2026-11-19

- `tasksmith.__version__` is now read from the installed package metadata instead of a hardcoded string.

## 0.2.0 - 2026-11-19

- Initial package layout with `TaskStore` port and `LocalTaskStore` file backend.