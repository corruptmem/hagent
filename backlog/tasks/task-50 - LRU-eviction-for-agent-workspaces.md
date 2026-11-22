---
id: TASK-50
title: LRU eviction for agent workspaces
status: To Do
assignee: []
created_date: '2026-11-22 20:40'
labels:
  - feature
dependencies: []
priority: medium
ordinal: 53000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When an agent workspace is full, writes fail with workspace_quota and only tool-result folders are pruned. Switch to least-recently-used eviction: when a write would pass the quota or the entry limit, delete the least recently used files until the new data fits. Pinned files (a keep/ folder and an explicit pin list) are never evicted. Tool-result files join the same LRU (their retention days still apply). The agent learns which files were evicted. A definition setting can turn eviction off and restore the current refuse-on-full behaviour.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Before an app write (output_file, workspace.copy, tool-result files and other workspace writes) that would pass the quota or the entry limit, the app evicts least recently used files until the write fits; it never evicts the file being written, files in use by a running sandbox, files under keep/, or pinned files; if not enough can be evicted, the write fails with workspace_quota as today
- [ ] #2 Last use is tracked reliably for app reads and writes (workspace.read, previews, downloads, copies, writes) and combined with file mtime and atime for access the app cannot see (sandbox code); the rule and its limits are documented
- [ ] #3 Tool-result files are part of the same LRU; their retention-days purge still runs; the separate tool_result_quota_share pruning is replaced (documented migration of the option)
- [ ] #4 Tools: pin and unpin a file (or folder), and the result of a write that evicted files lists the evicted paths; a sandbox run that passes the quota still stops, and afterwards LRU brings the workspace back under quota without evicting the run's own new files first
- [ ] #5 A definition setting (workspace.eviction, default lru, or off) with help text; off keeps today's behaviour; the workspace explorer shows last use and pinned state with a pin action
- [ ] #6 Tests cover eviction order, pinned and keep/ protection, the file being written, a running sandbox, the entry limit, tool results, the off setting, and concurrency with the per-workspace lock; docs/design.md and docs/api.md describe it
<!-- AC:END -->
