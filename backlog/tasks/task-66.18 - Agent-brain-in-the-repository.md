---
id: TASK-66.18
title: Agent brain in the repository
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 13:27'
updated_date: '2026-11-29 21:06'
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
- [x] #1 A conversation turn reads and writes its history only in the tree, and a restart continues from it
- [x] #2 The app commits the brain paths at the end of each turn without the agent's dirty files, and a test proves it
- [x] #3 The agent's tree tools refuse writes to the history paths, and a test proves it
- [x] #4 An existing SqliteStepStore conversation migrates into the tree once, and a test proves it
- [x] #5 Operational records stay in the app database and are not written to the tree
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation (commits fd5faa4, 1be451a, 3a33eb6):

- Brain folder: .hagent/ at the top of the tree (repos/brain.py). It holds history/ (harness FileStepStore) and chat.jsonl (chat transcript). The app makes both folders as root, mode 0755. Before each turn and each worker start, the app checks the folder. An entry of the agent at that path moves aside to .hagent-moved-<hex>.
- History: one FileStepStore for each agent (code/history.py). Settings: max_snapshots_per_run=1, media_store=None. ConversationSearch reads the same store. The tree keeps the newest 50 runs (MAX_TREE_RUNS) and always the run that the next turn continues from. git keeps the older runs.
- Brain commit: RepoService.commit_brain makes a plumbing commit (commit_files) with the author app at the end of each turn, before the reload point. It commits .hagent/ only. A path leaves main only when the tree no longer has it. A bad folder or more than 2000 files makes no commit. commit_files now also removes the removed paths from the index. git status of the app (dirty state, commit reminders, turn state) leaves out .hagent/.
- Protection: a separate set, not PROTECTED_PATHS (no approved content, no sync). The harness read-only patterns, the executor authorize, the RepoFiles backend, git.restore and the agent commit snapshot refuse or keep .hagent. The resident worker binds tree/.hagent read-only over /repo/.hagent (WorkerConfig.app_folders). Test and one-off copies leave .hagent out.
- Quota: the tree quota (room_error) and the worker quota guard skip a .hagent folder of root (sandbox usage skip=). The plan did not state this. Without it, the history used up the quota of the agent.
- Migration: ConversationRunner.prepare runs at each app start (failures logged; the start goes on) and before the first turn of each agent. A failed migration fails the turn with an error that starts with history:. The durable marker is the repository event history_migrated with detail.runs. The app opens the legacy SqliteStepStore only when its tables exist. The legacy rows stay in the database.
- Memory: knowledge/ (agent-owned; the agent commits it). The harness Memory capability is not used. The reasons are in design-code-first 11.3. The preamble names knowledge/ as memory and names .hagent/.
- Transcript: mirrored, not moved. code_turns.reply stays for the TASK-68 restart rule.
- Search for other readers of the old store: none. Agent reset changes the definition only. No delete path cleared the old conversation. The give_to chowns act on sandbox scratch folders only, not on the code tree.
- Tests: app/tests/test_code_brain.py (30 tests, one or more for each AC). Three test rigs now use the tree store.
- Follow-up: git growth. Each brain commit adds one loose snapshot object, and gc.auto is off. A repack task is needed (design-code-first 23).
- mise run check passes.

Review fix round (commit 4c4f22a):
- S1: ConversationRunner.prepare prunes to MAX_TREE_RUNS and commits after the first migration try (moved out of CodeComponent.migrate_history). A commit failure there is logged; the turn still runs. The prune means legacy runs past the newest 50 never reach git; only the legacy rows keep them. Tests: more than MAX_FILES/4 legacy runs (bounds monkeypatched), and a failing migration commit.
- S2: _save_brain gets the reply only for an ok turn (empty reply -> ""); _append_chat skips an invocation ID that chat.jsonl already holds, so the transcript keeps the first reply. TurnOutcome.reply is again the cut text also for a failed turn (as before). Rule stated in 11.5. The dedupe reads the transcript with read_chat, so it stops above 16 MiB (stated).
- S3: brain.files returns BrainFiles (found, skipped) and raises BrainError above MAX_TOTAL_BYTES = 256 MiB. commit_brain records brain_file_skipped (not an update kind, so the prompt does not show it).
- N1: history() logs a warning for each skipped run with no continuable snapshot (not _save_brain, where a failed turn has none). 11.3 states this and the fail-closed bad run.json.
- N2: NOT_BRAIN uses :(top,exclude,icase).hagent; test with .HAGENT/x, .Hagent/sub/y and .hagentx. The protected tops keep their exact-case dirty check (not changed).
- N3: copy_runs docstring and 11.3 state that tool_effects do not migrate.
- N4: prepare(agent_id, turn_id) fails the turn with a 'diverged' BrainError when the tree holds a run of that turn or later (turn ID from metadata, else the run ID). Only during a turn: the start check has no turn ID, and tests use turn IDs without code_turns rows.
- N5: 11.3 step store sentence, 5.3 commit moment sentence, preamble points to the tree tools and search_conversation_history instead of run_command.
Checks: related tests (brain, conversation, files, turn_tools, repos, runtime, sandbox, wakes) pass; ruff, ruff format --check and mypy pass.

Lead follow-up (commit fa1164e):
- S1 without history loss: ConversationRunner._commit_brain (prepare and each turn end) first commits the runs past the newest MAX_TREE_RUNS that main lacks (RepoService.brain_runs: run.json in main), in batches from brain.batches (each within MAX_FILES and MAX_TOTAL_BYTES, oldest first), with RepoService.commit_brain(runs=...), which reads only those run folders and removes no path. The prune then protects every run not in main. A failed batch is logged; its runs stay in the tree and the next commit tries again. Supersedes the earlier note that legacy runs past 50 never reach git. Tests: MAX_FILES+1 legacy runs (bounds monkeypatched): every run.json is in the git log, the first batch holds run 1, each commit reads at most MAX_FILES files, the tree holds MAX_TREE_RUNS; and a failed batch keeps its runs until a later commit.
- Protected case: git.changes() and dirty() leave out a protected top in another case (CORE.TOML, operator.md, Env/x). An icase exclude of the exact protected paths broke test_failed_index_update_keeps_the_commit_and_next_sync_repairs (dirty() must report a stale core.toml index entry), so the exact paths stay dirty files. Test: test_a_protected_path_in_another_case_is_not_a_dirty_file.
- Docs: 5.3 dirty rule, 11.3 Bound and Migration, api.md migration text.
Checks: 569 related tests pass; ruff, ruff format --check and mypy pass.

Verified: mise run check on impl2 after the merges (3677 passed, 11 skipped; integration 57 + 10; frontend 412), plus an independent hc review and a fix round. Follow-up: every legacy run reaches git in batches before the prune (fa1164e).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The code agent repository holds the full brain: conversation history in .hagent/history/ (harness FileStepStore, ConversationSearch on the same store), the chat transcript in .hagent/chat.jsonl, memory in knowledge/. The app commits only .hagent/ at the end of each turn (hardened git, batches within bounds, every run reaches git); .hagent/ is read-only to the agent; legacy SQLite history migrates once; operational records stay in the database. Verified: mise run check on impl2 after the merges (3677 passed, 11 skipped; integration 57 + 10; frontend 412), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
