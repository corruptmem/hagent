---
id: TASK-98
title: Remove the old private store of code agents with a migration
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-01 22:03'
updated_date: '2026-12-09 12:29'
labels: []
dependencies: []
priority: low
type: chore
ordinal: 141000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-95 found about 25 tests that cover the private store and analysis workspace that TASK-66.17 retired for code agents. Delete that code and its tests together with a migration that drops the stores, once no live agent uses them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No live agent reads or writes the old private store
- [x] #2 A timestamp migration drops the stores; the code and about 25 tests are removed
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Option (c), lead decision 2026-12-09:
1. Timestamp migration: delete each knowledge store with private = 1 whose owner is a code agent (also a deleted one). First remove its attachment from each version of the owner, so that a later save does not fail with store_not_found. Expected to match zero rows.
2. Remove retire_code_private_stores (agents/store.py), AgentService.retire_code_private_stores and its start-up call in AgentsComponent.start. Keep the _notes stores.
3. Workspaces start-up step: remove the old analysis workspace folder of each live agent without the analysis_workspace feature.
4. Remove helpers/legacy.py. Delete the tests that only serve the retired path; rewrite the scope tests that used a legacy store to use the private store of a pipeline agent. Keep the output_file_retired guard and its tests.
5. Migration test, start-up step test, design-code-first sections 10/16/18, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: AC1 condition is now true: all live agents are code agents, so no live agent uses the old private store.

Lead decision 2026-12-09: option (c): a timestamp migration that deletes only stores still private=1 and owned by a code agent (expected to match zero rows), plus removal of the start-up step and the legacy tests where they only serve the retired path. The _notes stores stay (operator asked on 2026-11-29 to keep that data). Keep the output_file_retired guard. Old analysis workspace folders: a start-up step removes them.

Batch 4 investigation (before the lead decision above):
2026-12-09 batch 4: stopped for an operator decision. No code change.
- The start-up step retire_code_private_stores (TASK-66.17, agents/store.py) already removed the private store of each code agent. It deleted an empty store. It kept a store with data as a shared store '<agent>_notes' with no owner and read access, because the lead asked on 2026-11-29 to keep that data. So no code agent has a private store now. The remaining 'stores' are these shared notes stores, with knowledge data.
- A migration cannot find these stores by a flag: they are ordinary shared stores (private=0, owner_agent_id NULL). Only the name suffix '_notes' and the description 'Notes of the code agent ... from before TASK-66.17.' mark them.
- Decision needed: (a) drop the '<agent>_notes' stores and their attachments (this deletes knowledge data that the operator chose to keep), or (b) keep them as shared stores and remove only the code and tests: retire_code_private_stores and its start-up call, helpers/legacy.py with its users in 10 test files (test_migrations, test_app_package, test_code_brain, test_code_cli, test_knowledge_stores, test_code_no_private_store, test_code_retention, test_code_shadow, test_code_turn_tools, test_tool_executor). Also decide if the output_file_retired refusal for code agents stays: it is a live guard (check_output, workspace_of), not only a legacy path.
- Also open: the old analysis workspace folders <data>/workspaces/<id> of code agents. A migration cannot delete files; a start-up step can.

Option (c), non-destructive and meets both ACs: a timestamp migration that deletes only stores still marked private = 1 whose owner_agent_id is a code agent (after the start-up step it should match zero rows), plus removal of retire_code_private_stores, its start-up call and the legacy tests. Note: the attachments of a store live in the definition JSON of each agent version, so a SQL migration cannot remove them; a start-up step or a definition rewrite must do it.

Implemented (batch 6):
- Migration 20261209104247_code_private_stores.sql. Both statements touch only the rows of the matched stores and their owners (no table rewrite). No revert file: the release before reads a definition without the attachment.
- Removed: retire_code_private_stores, RetiredStore, _store_is_empty, _with_read_access, the service method and the start-up call; helpers/legacy.py; the tests: copy/edit of an old code agent with a private store, the 6 tests of the old start-up step, the own-store dry-run command test (test_code_cli), the own-store run cases of the shadow store write test.
- Rewritten to keep scope coverage without a legacy store: test_code_shadow store cases (now all read_only refusals), test_knowledge_stores shadow test, test_code_turn_tools and test_code_cli out-of-reach store (a pipeline agent's private store), test_tool_executor other_store setup.
- Kept: output_file_retired guard and its tests; the owner check in _shadow_store_action (it now always refuses for a code agent).
- New: WorkspacesComponent.start removes the folder of each live agent without the analysis workspace; test test_the_start_removes_the_old_workspace_of_a_code_agent.
- Tests: test_code_no_private_store, test_migration_code_private_stores (new), test_code_shadow, test_knowledge_stores, test_code_turn_tools, test_tool_executor, test_code_cli, test_workspace, test_migrations, test_import_cycles: 633 passed, 1 skipped (needs root), then 396 passed on the fixed files. ruff and mypy clean.

Review fixes (branch batch6-fix): nit 98-1: the migration 20261209104247 removes the attachment of a matched store from the versions of each agent that attaches it, not only of the owner, and keeps an attachment with no store_id. The migration was not in a release, so the file changed in place. Nit 98-2: the start-up step removes the old workspace folder only for an agent whose harness has a repository and no analysis workspace; a machine agent or an agent of an unknown kind keeps its folder. Tests: test_migration_code_private_stores.py, test_code_no_private_store.py; both fail without the fix.
<!-- SECTION:NOTES:END -->
