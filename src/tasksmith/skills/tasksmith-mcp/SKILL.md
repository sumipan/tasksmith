---
name: tasksmith-mcp
description: How to read, create and change tasks through the tasksmith MCP server safely. Use before calling any tasksmith_* tool that writes.
---

# tasksmith MCP

## Read before a change

Call `tasksmith_list` (filters: owner, tag, status) or `tasksmith_show` and confirm the task id (`gid`) before any write. Never guess or construct an id. Use `tasksmith_intake_seen` to check whether a source item was already registered.

## What belongs in a task

A task is work someone must still do:

- a human step (owner `HUMAN`),
- a later check by an agent (owner `AI` with an executor),
- a wait on something outside (`tasksmith_external_add`).

Do not use a task for code changes tracked elsewhere, for notes about decisions, or for finished work.

## Creating a task

- One task is one action whose completion is observable. Name it with a verb that states that action.
- Reuse an existing tag from `tasksmith_tags` instead of inventing a new spelling.
- Set `due_on` only when a date was actually given.
- Put the source (URL, thread) in references and runnable steps in the procedure.
- State where each deliverable goes.
- Check field names and allowed executor values with `tasksmith_fields`.
- When you create or change more than one task, call `tasksmith_create` or `tasksmith_update` with `dry_run: true` first.
- A human step inside a chain of tasks (it depends on, or is depended on by, another task) needs `flow: dag` so that tick sends the request and reminders. Without it the chain stops at that step.
- Such a task goes through the design gate for `dag` nodes, so acceptance criteria are required.
- New tasks start in `REVIEW`. Record progress with `tasksmith_comment`.

## Do not

- Do not call `tasksmith_approve`, `tasksmith_done`, `tasksmith_cancel`, `tasksmith_reopen` or `tasksmith_update` on a task owned by a human unless that human asked you to.
- Do not run coordinator operations. The CLI commands that have no MCP tool (listed in the `MCP server` section of the README) are run by an operator or a scheduler, not by agents.

## On errors

A failed call returns `isError: true`. Read `error.code` and `error.hint` in the tool result, correct the call, and do not retry the same call unchanged. For `tasksmith_create` with failed items, fix only the failed items.
