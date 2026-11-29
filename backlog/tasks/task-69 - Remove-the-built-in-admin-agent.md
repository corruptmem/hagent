---
id: TASK-69
title: Remove the built-in admin agent
status: Done
assignee:
  - '@builder-69'
created_date: '2026-11-29 13:40'
updated_date: '2026-11-29 21:06'
labels: []
dependencies: []
priority: medium
ordinal: 106000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-11-29: remove the built-in admin agent entirely. Remove its built-in definition and start-up creation (app/src/hagent_app/builtin/admin.py, builtin/component.py), the admin-only tools (tools/admin.py) and the admin special cases in the scope check, executor, approvals and prompts, the reset-to-built-in-default action for it (TASK-32), its UI entry points, and its docs (docs/design.md, docs/api.md). Add a start-up migration that deletes the existing admin agent with its private store, its chat history and its HA device and entities (through the integration link), and logs it. The built-in reference knowledge store (ID ...0a01, builtin/reference.py) exists for the admin agent: other agents attach it read only, so detach it from every agent in the migration and delete it, or keep it as a plain store if an agent still uses it (decide, explain in the notes). The manage tool group is generic: keep it unless only the admin agent uses it, and say which in the notes. Update hagent/CHANGELOG.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A fresh install creates no admin agent, and a test proves it
- [x] #2 An existing admin agent, its private store and its HA entities are removed at start-up once, and a test proves it
- [x] #3 No code path names the admin agent any more (grep in the implementation notes), and mise run check passes
- [x] #4 Other agents that attached the reference store keep working, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Replace the admin agent creation in builtin/component.py with a start-up removal: find the live agent with builtin_key 'admin', delete it through AgentsService.delete (private store delete, fall back to keep if another agent attaches it), delete its history entries, log it. Idempotent because the deleted row keeps its key.
2. Delete builtin/admin.py and the POST api/agents/builtin/admin route.
3. Remove the built-in agent machinery: create_builtin, builtin_definition, set_builtin_definition, the built-in branch of reset_target, BuiltinExistsError, Agent.builtin and builtin_key and the API fields. Keep the DB columns and old migrations.
4. Keep the reference store (...0a01) as a plain built-in read-only store: its content is generic hagent reference text. Update docstrings.
5. Keep the manage tool group, the HA admin level, tools/admin.py and ha.admin_* tools: they are generic (the admin agent had HA level none).
6. Frontend: remove AskAdmin, about.ts, findAdmin, createAdminAgent, admin buttons and chips, the AgentReset built-in branch, AdminAgent.test.tsx.
7. Tests: fresh start creates no agent; seeded admin agent with private store, history and managed output is removed once; an agent that attaches the reference store keeps working; integration removes the device of a deleted agent.
8. Docs: design.md, api.md, CHANGELOG Unreleased. Run mise run check. Commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (builder-69):
- builtin/admin.py deleted. builtin/component.py no longer creates an agent and has no route. On start it writes the reference store, then remove_old_builtin(): it finds the live agent with builtin_key 'admin' and calls AgentsService.delete(id, 'delete'). On StoreInUseError (another agent attaches the private store) it deletes with 'keep'. Then it deletes the history_entries of the agent (the chat). It logs a warning. Idempotent: the deleted row keeps its key, so the next start finds no live agent.
- HA device and entities: the normal delete publishes agents/deleted. The link sends agent_removed for it (app/tests/test_link.py::test_agent_changes_reach_the_integration), and a later hello leaves the agent out. The integration removes the device on both paths (integration/tests/test_init.py::test_agents_appear_update_and_disappear and ::test_hello_after_reconnect_removes_agents_deleted_meanwhile). The builtin component starts before the link, so on a normal start the first hello already lacks the agent. delete_agent also deletes managed_outputs. New test test_builtin.py::test_the_removal_publishes_the_normal_delete_event proves the event.
- Reference store (...0a01): kept as a plain built-in read-only store. Its content is generic hagent reference text (design parts, API definition section, rule templates, definition schema), not admin-specific, and other agents (including a code agent on the live install) attach it read only. No detach needed. Test: test_agents_that_attach_the_reference_store_keep_working.
- Built-in agent machinery removed: AgentService.create_builtin, store.builtin_agent/builtin_definition/set_builtin_definition, the built-in branch of reset_target, BuiltinExistsError and builtin_exists, Agent.builtin/builtin_key, the builtin/builtin_key API fields of an agent, the builtin field of GET defaults and reset preview. DB columns builtin_key and builtin_definition stay (old migrations and the removal need them). Applied migrations unchanged.
- Kept: the manage tool group (generic: any definition sets tools.manage). Kept: tools/admin.py, ha.admin_read/ha.admin_change, and the 'admin' special cases in scope, executor, approvals and rules: they belong to the HA level 'admin', which any definition can set. The admin agent had HA level none. turns/prompt.py had no admin-agent code.
- Frontend: removed AskAdmin, findAdmin/ADMIN_KEY, createAdminAgent, the create/ask buttons in AgentsList, the built-in chip on agents (AgentsList, Shell), AskAdmin in Trace and Rules, the built-in branch in AgentReset, AdminAgent.test.tsx. help ADMIN split into BUILTIN (store mark/text) and ABOUT (chat about text). The chat 'about' search parameter stays (generic, and it keeps the Chat.tsx diff to one comment line for TASK-68).
- Docs: design.md 7.3 is now 'Built-in reference store' with the removal; manage group text generic. api.md: route, builtin fields and builtin_exists removed. CHANGELOG Unreleased entry. Comments in Dockerfile, package-app.sh; spikes/task-21/smoke.sh now expects zero agents.
- Grep 'admin agent|admin_definition|ADMIN_KEY|builtin/admin|ensure_admin|AskAdmin|findAdmin|createAdminAgent|admin_approval_tools' outside backlog/CHANGELOG: only the removal docs (design.md 7.3, api.md migration 1300 note), old migration 0102 comments, migration test fixtures, and test_builtin.py (the removal tests). No code path creates or serves the admin agent; the only code that names it is REMOVED_KEY in builtin/component.py.

Checks: mise run check with TMPDIR=/dev/shm/hagent-69. Lint, format, mypy (app and integration), integration tests (57 + 10) and frontend (389) passed. The app pytest run failed with sqlite 'disk I/O error' and 'OSError: [Errno 122] Disk quota exceeded' on /dev/shm, which the parallel builders share; a rerun of all 40 affected test files passed (864 passed, 6 skipped). One frontend timing test (Markdown 'renders many urls quickly') failed once under load and passed alone. Commit c7ee1d0.

Correction: the chat timeline reads the invocations table, not history_entries. The removal deletes history_entries (the agent history that turns read), but the invocation records, which hold the chat requests and responses, stay for the audit trail as for every deleted agent. No route serves the chat of a deleted agent. Docs, CHANGELOG and the component docstring say so (commit 37598a3). If the lead wants the invocation rows gone too, that needs a delete across the tables that reference invocations; not done here.

Review fix round (a28b5d4):
- Merged impl2. Conflicts: agents/service.py keeps import logging and drops the unused Sequence; CHANGELOG puts Unreleased above 0.5.2; design.md 7.3 says 'up to 0.5.2'.
- BuiltinComponent.start catches Exception for the removal, logs it and goes on; the next start tries again. No noqa: the ruff config does not enable BLE001, so ruff (RUF100) rejects the directive. Test: test_a_failed_removal_does_not_stop_the_start.
- The removal deletes the history entries of every agent that service.delete returns (the agent and its sub-agents). Test: test_the_removal_forgets_the_history_of_the_sub_agents. delete_agent itself does not touch history_entries, so the test fails without the fix.
- Removed the chat about feature: components/about.ts, ABOUT in help.ts, the about search handling of the chat route, the about prop of Chat and Thread, and its Chat test. Nothing else used it. CHANGELOG and design.md updated.
- Checks: ruff check, ruff format --check, mypy (394 files), related app tests (test_builtin, test_agents_reset, test_http_server, test_manage_changes, test_manage_tools, test_agent_core, test_link, test_agents_api: 232 passed), npm run check (39 files, 412 tests). Not run: full app pytest and the integration tests.

Verified: mise run check on impl2 after the merges (3677 passed, 11 skipped; integration 57 + 10; frontend 412), plus an independent hc review and a fix round.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @builder-69
created: 2026-11-29 13:45
---
Divergence from the description: tools/admin.py, ha.admin_read/ha.admin_change and the admin special cases in scope, executor, approvals and rules belong to the generic HA level 'admin', not to the admin agent. The admin agent had HA level none and never used them. I keep them. The manage tool group is generic too (any definition sets tools.manage) and stays.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed the built-in admin agent: no creation on a fresh install; a start-up removal deletes an existing admin agent through the normal delete path (private store, outputs, history of it and its sub-agents; HA device through the link), failures logged without stopping the start; the reference store stays as a plain read-only store; the HA level admin and the manage group stay as generic features; the dead about feature is gone. Verified: mise run check on impl2 after the merges (3677 passed, 11 skipped; integration 57 + 10; frontend 412), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
