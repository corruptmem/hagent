---
id: TASK-35
title: Analysis workspace and file output from existing tools
status: To Do
assignee: []
created_date: '2026-11-22 03:28'
updated_date: '2026-11-22 03:30'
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
- [ ] #1 Each agent has one workspace with a quota from the definition and a settings default; a write that would pass the quota fails with a clear error and writes nothing
- [ ] #2 ha.get_history, ha.get_statistics, memory.search, memory.read_turn, memory.rule_stats and knowledge.read accept an output file; the file holds the full result and the model gets only the summary
- [ ] #3 A new memory tool exports the agent's own invocation records for a time range to a workspace file
- [ ] #4 Workspace tools list, read (clipped), delete and copy files, and save a file to a read_write store; paths cannot leave the workspace (tests for .., absolute paths, symlinks)
- [ ] #5 Each data tool with an output file has a test that an out-of-scope call writes no file and never reaches HA or the store
- [ ] #6 The management UI shows the workspace files of an agent and can delete files and clear the workspace; docs/api.md and docs/design.md describe the workspace and the output-file argument; mise run check passes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead): build the workspace on pydantic_ai.workspaces (Workspace / LocalWorkspace) and the harness FileSystem capability where they fit, so that TASK-36 (BubblewrapSandbox around the same workspace) and TASK-37 (ToolOutputLimits spills into the same workspace) share one folder per agent.
<!-- SECTION:NOTES:END -->
