---
id: TASK-66.18
title: Agent brain in the repository
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-29 13:27'
updated_date: '2026-11-29 19:32'
labels:
  - code-first
dependencies:
  - TASK-68
  - TASK-66.17
parent_task_id: TASK-66
priority: high
ordinal: 104000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-11-29: the repository of a code agent is a full copy of its brain. Move into the tree: the conversation history (harness StepPersistence with the built-in FileStepStore instead of SqliteStepStore; compaction summaries are inside the snapshots), the chat transcript of the conversation (TASK-68), and agent memory (decide between the harness Memory capability with FileStore over a tree folder, or knowledge/ as the memory folder; prefer one place, explain the choice). ConversationSearch reads the same store through SnapshotHistorySource. The app writes the history folder and commits it with its own plumbing commit at the end of each turn (only the brain paths; the agent's dirty files stay dirty), so each commit holds matching code and brain. The history paths are protected: the agent reads and searches them with its tree tools, only the app writes them; the operator can still edit them with git. Operational records stay in the app database only (operator decision): audit log, shadow writes, invocation log, cost meter, error fingerprints, fix attempts and blocks. Migrate the existing SqliteStepStore conversation of each code agent into the tree once. Keep git growth bounded (for example keep only the newest complete snapshot per run in the tree; git keeps the older ones). Update docs/design-code-first.md (section 5 layout, 11.3 history, the reuse table) and docs/api.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A conversation turn reads and writes its history only in the tree, and a restart continues from it
- [ ] #2 The app commits the brain paths at the end of each turn without the agent's dirty files, and a test proves it
- [ ] #3 The agent's tree tools refuse writes to the history paths, and a test proves it
- [ ] #4 An existing SqliteStepStore conversation migrates into the tree once, and a test proves it
- [ ] #5 Operational records stay in the app database and are not written to the tree
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Brain folder .hagent/ at the top of the tree (repos/brain.py): history/ (FileStepStore, 1 snapshot per run, no media store, newest 50 runs in the tree) and chat.jsonl (chat transcript mirror). The app makes it root-owned 0755; an agent-made entry moves aside.
2. Protection: a separate app-written set (not PROTECTED_PATHS). File tools, the remove tool, the tree tool authorize, git.restore and the agent commit refuse or keep it. The resident worker binds tree/.hagent read-only over /repo/.hagent. Test and one-off copies leave it out.
3. Conversation: a per-agent FileStepStore in the tree; ConversationSearch on the same store. Restart continues from the tree.
4. End of each turn: append the chat entries, prune old runs, then one app plumbing commit of .hagent/ only (commit_files; the index loses removed paths). Before the reload.
5. Dirty checks (state, commit reminders) leave out .hagent/.
6. Migration of each SqliteStepStore conversation into the tree once, marker event history_migrated in code_repo_events; at start (logged, failures do not stop the start) and before the first turn of an agent.
7. Memory: knowledge/ (agent-owned, agent commits). Explain in the design.
8. Tests for each AC; docs (design-code-first 5, 7, 11.3, 11.5, 18, 19), api.md, CHANGELOG.
<!-- SECTION:PLAN:END -->
