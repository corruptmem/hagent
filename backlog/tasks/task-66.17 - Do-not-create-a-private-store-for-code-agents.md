---
id: TASK-66.17
title: Retire the private store and analysis workspace for code agents
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 13:14'
updated_date: '2026-11-29 19:24'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: medium
ordinal: 102000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Design-code-first section 18 replaces the private knowledge store of a code agent with knowledge/ in the tree, and the analysis workspace with workspace/. But POST api/agents still creates a private store for a code agent (seen live: the heating code agent got an empty <name>_private store). Do not create one for kind code, and do not offer the private store, memory or analysis workspace tools to a code agent. Shared stores stay attachable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Creating a code agent creates no private store, and a test proves it
- [x] #2 Pipeline agents keep their private store, and a test proves it
- [x] #3 In a code turn, a data tool with output_file writes into the working tree through the tree checks, or refuses with a message that names the tree tools; a test proves no write reaches the analysis workspace
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. create_agent: no private store for kind code; _check_stores takes an optional private store ID and runs on every update.
2. copy_agent: a code copy drops the attachment to the private store of the source.
3. check_output refuses output_file for kind code (output_file_retired), and workspace_of refuses kind code as a backstop.
4. Tests: no store for a code agent, pipeline unchanged, copy, output_file refusal (live and shadow), no memory/workspace tools for code.
5. Docs: design-code-first 11.4, 16, 18; api.md; CHANGELOG.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Seen live 2026-11-29 11:10: in a code turn, knowledge.read with output_file wrote knowledge/heating-model.md, knowledge/thermal-model.md and state/params.json into the old analysis workspace (<data>/workspaces/<id>), not the repository. The Workspace screen shows these files, and the agent may believe they are in its tree. For code agents, an output_file of a data tool must write into the working tree (for example below workspace/ or the given tree path, through the tree write checks), or the parameter must be refused with a clear message. The Workspace screen for a code agent should show the tree (TASK-66.13.1) or say that the tree replaces it.

Lead, 2026-11-29: the operator wants the private store of existing code agents removed too. Add a start-up migration (or an operator action): for each code agent, delete its private store when it is empty; when it is not empty, keep the store, attach it read only, stop calling it private, and log it. Also allow DELETE of the analysis workspace folder of a code agent to remove the folder itself.

Built (TASK-66.17):
- create_agent makes no private store for kind code. The copy of a code agent gets none and drops the attachment to the private store of the source. _check_stores takes an optional private store ID and now runs on every edit and draft check, also for an agent with no private store.
- output_file: refused, not written into the tree. check_output (workspace/output.py) refuses output_file for kind code with output_file_retired, after the scope check and before any read. So one check covers the conversation, code, shadow calls, python.run and code.test_invoke. The message names write_file, edit_file and hagent.files.write_atomic. workspace_of refuses kind code too (ToolUnavailableError), as a second guard for the workspace and sandbox tools. Reason: a tree write needs a second write path with the protected files, path rules, quota and the expected_hash rule of state/; from code it also puts uncommitted files into the tree. The refusal needs none of this.
- The memory, workspace and sandbox tools were already outside CODE_TOOL_NAMES, so the conversation and the client library did not offer them. A test now proves it.
- Lead scope (impl2 notes): start-up migration retire_code_private_stores (agents/store.py), called from AgentsComponent.start through AgentService, only with code_agents on. Empty store that no other live agent attaches: delete store and attachment. Else: private=0, no owner, attachment access read. New definition version with change edit (the agent_versions CHECK allows no other value; no schema change). Each store is logged with a warning. Idempotent.
- Lead scope: DELETE api/agents/{id}/workspace for a code agent clears it, then removes the folder (Workspaces.remove_folder, not marked as removed, so a later read gives an empty listing). Reply adds folder_removed.
- Tests: app/tests/test_code_no_private_store.py (19 tests). helpers/legacy.py gives a code agent a private store as from an earlier version, for the shadow and scope tests that need one. The code and conversation case tables map workspace_off, output_format and workspace_path to output_file_retired for output_file cases.
- Docs: api.md (Code agents, Create, Copy, Delete, Clear the workspace, Output files), design-code-first 11.4, 16, 18 (as-built note), CHANGELOG Unreleased.
- Not changed: the frontend (Workspace screen is TASK-66.13.1); OUTPUT_FILE_HELP texts, so the generated client modules stay the same.
- Check env: integration/.venv had a half-installed homeassistant (83 component folders) after the first parallel sync in this new worktree; uv sync --reinstall-package homeassistant fixed it.

Checks (commit 8889412): ruff, ruff format, mypy strict, the integration type check and the integration tests pass. App pytest: 3562 passed, 10 skipped, 13 failed. The 12 failures in test_code_envs.py come from the /dev/shm user quota. The parallel task runs used it up, so multiprocessing cannot create a semaphore. The code envs code is not changed. test_workspace_eviction passed again on tmpfs. It failed only once, when TMPDIR was on ext4, because of the block size. Frontend: 395 of 397 pass. The 2 timing tests (Markdown many urls, Invocations wait) pass when run alone, and the frontend is not changed. Run test_code_envs.py again when /dev/shm has space.

Review fix round (commit 8d57bc3):
- A kept store now gets the name <agent>_notes (the next free name, through _store_name) and the description 'Notes of the code agent X from before TASK-66.17.'.
- AgentsComponent.start catches a failure of retire_code_private_stores, logs it and continues. The transaction rolls back; the next start tries again.
- Removed '(also to your own private store)' from the code conversation prompt and from the python.run description.
- Tests: legacy code agent with code_agents off keeps its store and version; kept-store name and description; free name when <agent>_notes is taken; migration failure does not stop the start. Renamed test_the_migration_runs_in_one_transaction to test_the_migration_changes_nothing_for_a_code_agent_with_no_store.
- Docs: rewrapped the long lines in design-code-first.md section 16/17 bullets; section 18 as-built notes the name, the failure handling, the restore refusal and the pinned files. api.md: restore after a deleted store fails with store_not_found; the folder delete removes pinned files and keep/.
- Checks: related suites 757 passed, 2 skipped; touched tests re-run 29 passed; ruff, ruff format --check and mypy pass.

Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round. Review: scratchpad review66.17 (accept with fixes; fixes in 8d57bc3).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
New code agents get no private store; data tools refuse output_file for code agents (output_file_retired), so nothing reaches the analysis workspace; memory, workspace and sandbox tools are not offered; a start-up migration removes the empty private store of existing code agents (a store with data stays, renamed, attached read only); the workspace delete removes a code agent's folder. Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
