---
id: TASK-98
title: Remove the old private store of code agents with a migration
status: To Do
assignee: []
created_date: '2026-12-01 22:03'
updated_date: '2026-12-09 10:22'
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
- [ ] #1 No live agent reads or writes the old private store
- [ ] #2 A timestamp migration drops the stores; the code and about 25 tests are removed
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find what the old private store is now: retire_code_private_stores (agents/store.py, TASK-66.17), helpers/legacy.py and its 10 test files, the output_file_retired cases.
2. Stop for an operator decision before a migration deletes data (see notes).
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
<!-- SECTION:NOTES:END -->
