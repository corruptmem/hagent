---
id: TASK-35
title: Analysis workspace and file output from existing tools
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 03:28'
updated_date: '2026-11-22 04:30'
labels:
  - feature
dependencies: []
priority: high
ordinal: 38000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents need data as files for analysis in the sandbox (TASK-36). Each agent gets a private analysis workspace: a folder under the app data folder with a size quota. The existing data tools get an optional output-file argument. When an agent gives it, the tool writes its full result as a file in the workspace (CSV or JSON, or Parquet if a dependency is acceptable) and returns only a short summary to the model: the path, the row count, the columns or keys, the time range and the size. The data never goes into the prompt in that case.

Tools to cover: ha.get_history, ha.get_statistics, memory.search, memory.read_turn, memory.rule_stats, knowledge.read and knowledge.list (store files, including CSV and JSON files that people upload), and a new memory tool that exports the agent's own invocation records (source, times, inputs, results, status, cost, tool calls) for a time range. Each tool keeps its scope check: a file is written only after the check passes. A workspace tool group lists, reads (clipped), deletes and copies workspace files, and can save a workspace file to a read_write knowledge store. The management UI shows each agent's workspace files with size and lets an admin delete them or clear the workspace.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each agent has one workspace with a quota from the definition and a settings default; a write that would pass the quota fails with a clear error and writes nothing
- [x] #2 ha.get_history, ha.get_statistics, memory.search, memory.read_turn, memory.rule_stats and knowledge.read accept an output file; the file holds the full result and the model gets only the summary
- [x] #3 A new memory tool exports the agent's own invocation records for a time range to a workspace file
- [x] #4 Workspace tools list, read (clipped), delete and copy files, and save a file to a read_write store; paths cannot leave the workspace (tests for .., absolute paths, symlinks)
- [x] #5 Each data tool with an output file has a test that an out-of-scope call writes no file and never reaches HA or the store
- [x] #6 The management UI shows the workspace files of an agent and can delete files and clear the workspace; docs/api.md and docs/design.md describe the workspace and the output-file argument; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New package app/src/hagent_app/workspace: AgentWorkspace (one per agent, folder data_dir/workspaces/<agent ID>) with safe path resolution (lexical check, lstat walk that refuses symlinks and non-regular files, realpath backstop), quota check under a per-agent lock, atomic write, list, clipped read, delete, copy, usage and clear. It exposes a pydantic_ai Workspace(LocalWorkspaceBackend) for TASK-36 and TASK-37. Unit tests for .., absolute paths, symlinks, FIFOs and quota.
2. Definition: tools.workspace group flag (default off) and workspace.quota_mb (null = settings default). Settings: workspace_quota_mb. Frontend fixtures, help text and form controls.
3. WorkspacesComponent: resolves the quota, removes the folder when an agent is deleted, removes orphan folders at start; ToolEnv.workspaces handle; default_components and test_http_server.
4. output_file argument on ha.get_history, ha.get_statistics, memory.search, memory.read_turn, memory.rule_stats, knowledge.read and knowledge.list. The extension selects CSV or JSON. The tool writes the full, scope-filtered result and returns only a summary. Full-content store methods for knowledge.read and memory.read_turn. A dry run writes no file.
5. New memory.export_invocations tool (own non-test invocations in a time range, with cost and tool calls).
6. Workspace tool group: workspace.list, workspace.read (clipped), workspace.delete, workspace.copy, workspace.save_to_store (needs a read_write attachment; approval rules for knowledge and knowledge.write apply to it).
7. Out-of-scope tests for each tool with an output file: no file, no HA command, no store call.
8. Management API: list, delete a file, clear the workspace; change events; docs/api.md.
9. UI: Workspace tab in the agent view with help text; screenshots at 390 px and 1280 px, light and dark.
10. docs/design.md; config.yaml backup_exclude for workspaces; merge impl2; mise run check.

Review fixes (branch task-35-fix): M1 hard links and other devices refused in reads; L1 save_to_store binds approved content; L2 stale temp files removed and not counted; L3 entry limit (setting) and folders only after the quota check; L4 no write after agent delete; L5 chunked copy and invocation-ID tool-call query; N2 redaction of full turns and exports; N3 bound on read offset.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): build the workspace on pydantic_ai.workspaces (Workspace / LocalWorkspace) and the harness FileSystem capability where they fit, so that TASK-36 (BubblewrapSandbox around the same workspace) and TASK-37 (ToolOutputLimits spills into the same workspace) share one folder per agent.

Implementation (branch task-35):
- workspace/files.py: AgentWorkspace, one for each agent at <data folder>/workspaces/<agent ID>. Path rules: check_path refuses absolute paths, '.', '..', empty parts and more than 8 parts. Each operation opens the folders one by one with O_NOFOLLOW, so any symlink on the path fails. A read refuses a non-regular file (FIFO, device). A write goes to a temporary file and then os.replace. A per-agent asyncio lock holds the quota check and the write together. Usage is an lstat walk of the disk, so files from the sandbox count too.
- AgentWorkspace.workspace gives the same folder as a pydantic_ai Workspace(LocalWorkspaceBackend) for TASK-36 (BubblewrapWorkspace wraps it) and TASK-37 (ToolOutputLimits spill store). That object does not confine paths, so the model never gets it as a tool. The harness FileSystem capability is NOT attached: its tools would skip ToolExecutor (no scope check, no denied-call log).
- Definition: tools.workspace (default off) and workspace.quota_mb (null = setting). Setting: workspace_quota_mb (default 100 MiB).
- output_file on ha.get_history, ha.get_statistics, memory.search, memory.read_turn, memory.rule_stats, knowledge.read and knowledge.list. authorize checks, in this order: the scope, the format (extension .csv/.json), the workspace group (workspace_off), then the path on disk (workspace_path, a recorded denial). run writes the file after the post-scope filter. A dry run writes no file (written: false). knowledge.read copies the whole item as it is (new full=True on KnowledgeStore.read). memory.read_turn writes unclipped results (new full=True on HistoryStore.read_turn).
- New memory.export_invocations (HistoryStore.invocations): own non-test invocations in a time range (at most 366 days, limit 10000), with cost_usd and the tool calls of the turns.
- Workspace group: workspace.list, read (clipped at a line break, next_offset), delete, copy, save_to_store. save_to_store needs a read_write attachment and the knowledge group. New Tool.approval_refs makes approval rules for knowledge and knowledge.write apply to it.
- WorkspacesComponent: routes GET/DELETE api/agents/{id}/workspace and DELETE .../workspace/files/{path}, change event topic workspaces. It removes the folder on the agents/deleted event, and removes orphan folders at start. An agent reset keeps the workspace.
- UI: Workspace tab after Chat, with help text, Explain toggletips, TableWrap and confirmation dialogs. Definition form and settings have the new fields with help text.
- Backups: workspaces are derived data and can be large, so hagent/config.yaml gets backup_exclude ('*/workspaces', '*/workspaces/*'). OPEN: I could not confirm the exact Supervisor glob semantics (base path, whether a folder match skips its content). Check them on a test install before release.
- Parquet: not added (pyarrow is large). CSV and JSON only. Proposal: ask the lead if Parquet is wanted for TASK-36 analysis.
- Quota limit: the sandbox (TASK-36) writes outside these methods. The quota check counts those files, but cannot stop a sandbox write. TASK-36 needs its own size limit (for example a tmpfs size or a check after each run).

Validation: mise run check passes (exit 0): lint, mypy, app 1532 tests, integration 43 + 10, frontend 200 tests. New app/tests/test_workspace.py (48 tests: path rules, symlinked file and folder, symlinked workspace root, FIFO, quota and parallel quota, output file content and summary, dry run, definition quota, export query on a real database, save_to_store and approval refs, API routes, delete event). test_tool_executor.py WORKSPACE_CASES: 33 out-of-scope cases. The main test now also asserts that no workspace file appears, changes or goes, and that nothing outside the workspace changes. Screenshots of the Workspace tab at 390 px and 1280 px, light and dark (headless Chrome, Vite dev server, stub API), checked by eye: the table scrolls inside TableWrap at 390 px.

Review fixes (branch task-35-fix, commits 6270c90, 71bf55b, 2335f97):
- M1: a read (workspace.read, read_all, copy, save_to_store) refuses a file with st_nlink != 1 or with another st_dev than the workspace folder (workspace_path). check(readable=True) applies the same rule in authorize. A write over a hard link and a delete of it stay permitted. Design 13.5 and section 19 state the rule.
- L1: save_to_store reads the file in authorize. The request holds content_sha256 and content_chars. run writes the carried text. Prepared.recheck compares the SHA-256 after an accept and gives approval_stale on a change.
- L2: regular .hagent-tmp-* files do not count in usage or listing. The next write removes them under the lock. WorkspacesComponent.start runs Workspaces.sweep. check_path refuses the prefix on every part. A folder or FIFO with the prefix still counts.
- L3: new setting workspace_max_entries (100 to 1,000,000, default 10,000; key/value store, no migration). The usage walk stops at the limit. A write opens the existing folders, checks entries and quota, and only then creates the missing folders. Error code workspace_entries.
- L4: Workspaces.remove marks the ID as removed under the lock. Workspaces.get refuses a removed ID (WorkspaceError not_found). An AgentWorkspace that a turn still holds fails with not_found and never creates the folder. Reads no longer create the folder.
- L5: copy moves data in 1 MiB parts (pread and write) and copies at most the size that the quota check saw. The export tool-call query reads only the selected invocation IDs, in batches of 500.
- N2: memory.read_turn output files and memory.export_invocations pass scheduler.redact.redact and then ToolEnv.manage.redact (link secret, API keys) before encoding.
- N3: workspace.read offset is at most MAX_QUOTA_BYTES (100,000 MiB).
- Interface changes for task-36: AgentWorkspace and Workspaces take new keyword-only arguments (max_entries, is_removed) with defaults. Workspaces.get raises WorkspaceError(not_found) for a deleted agent. New codes workspace_entries; new methods sweep(); check() takes readable. The listing has max_entries.
- Open notes (not fixed): N1 backup_exclude patterns need a check on a test install. N4 knowledge.read output_file accepts any extension: task-36 must never run a workspace file because of its name. N5 sandbox writes bypass the quota lock: task-36 needs its own size limit. A sandbox bind mount of a folder inside the workspace could still make rmtree (delete, clear) remove content of the mount source; the read rule covers reads only. task-36 should keep mounts out of the app mount namespace.
Validation: mise run check passes (exit 0): app 1551 tests (19 new in test_workspace.py), integration 43 + 10, frontend 200.

Follow-up checks: a new test proves that ToolEnv.manage.redact (link secret, API keys) runs on memory.read_turn and memory.export_invocations files. ManageReader.redact does not raise before start; the secret list is then empty. Agent IDs are always new uuid4 values (agents/store.py create_agent), so a removed ID never comes back and Workspaces._removed needs no reset. Design 13.5 now says that the entry limit bounds the walk cost only for content that the app writes: os.fwalk reads each folder as a whole, so a folder that the sandbox fills stays a task-36 concern (N5). Private helpers of AgentWorkspace changed (task-36 merge note): _open_parent(path) returns (fd, name, root_dev) and has no create flag; writes use _open_existing and _store_sync; reads use _open_file; _usage uses _scan; reads and listing() no longer create the root.

Lead review: merged into impl2 (fa3509e) with the review fixes (b0e5e76). Security review: 0 high, 1 medium, 5 low, 5 notes; M1 and L1-L5, N2, N3 fixed with tests. N1 (backup_exclude) needs a live backup check; N4/N5 go to task-36. mise run check passes on impl2: 1552 app, 53 integration, 200 frontend tests.
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 04:02
---
Proposed follow-ups (not created): 1. Confirm the Supervisor backup_exclude pattern rules on a test installation ('*/workspaces', '*/workspaces/*' in hagent/config.yaml). 2. TASK-36 needs its own size limit for sandbox writes: the quota check counts files on disk but cannot stop a sandbox write. 3. Parquet output if pyarrow is acceptable in size (only CSV and JSON now). 4. hagent/CHANGELOG.md entry at the next release.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each agent now has one analysis workspace under the app data folder, with a quota from the definition or the workspace_quota_mb setting. Seven data tools take an optional output_file: the tool writes its full, scope-filtered result as CSV or JSON (knowledge.read copies the item as it is) and returns only a summary. The new memory.export_invocations exports the agent's own invocations. The workspace tool group lists, reads (clipped), copies and deletes files, and saves a text file to a read_write store, under the knowledge approval rules. Path rules refuse absolute paths, '..' and every symlink, with O_NOFOLLOW on each step. The management UI has a Workspace tab to delete files or clear the workspace. Deleting an agent removes its workspace, and backups leave workspaces out. The same folder is available as a pydantic_ai Workspace for TASK-36 and TASK-37. Verified with mise run check, 48 new workspace tests, 33 new out-of-scope cases, and screenshots. Review fixes (branch task-35-fix): reads refuse hard links and other file systems; save_to_store binds the approved content (approval_stale on a change); left-over temp files do not count and are removed; a workspace_max_entries setting limits entries; no write recreates the folder of a deleted agent; copy works in parts; the export query reads only the selected invocations; full exports are redacted; the read offset has a bound. Verified with 20 new regression tests and mise run check. Open: confirm the Supervisor backup_exclude glob syntax (N1); Parquet not added; N4 and N5 belong to TASK-36.
<!-- SECTION:FINAL_SUMMARY:END -->
