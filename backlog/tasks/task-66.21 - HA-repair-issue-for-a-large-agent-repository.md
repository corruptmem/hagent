---
id: TASK-66.21
title: HA repair issue for a large agent repository
status: In Progress
assignee: []
created_date: '2026-11-29 23:10'
updated_date: '2026-12-09 10:26'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66
priority: low
ordinal: 108000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-66.20 shows a git size warning in the Code tab and logs it once a day when an agent repository passes repo_git_warning_mb. Raise an HA repair issue for it too, through the link (a protocol revision and an integration change, docs/link.md), and clear the issue when the size falls below the limit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Above the limit the integration shows one HA repair issue for the agent, and it clears below the limit; tests on both sides
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. ReposComponent.measure: at start and each hourly pass, measure the git directory of each code agent; size_warning() for the link; on_size_change marks the agent.
2. Link revision 13 (shared with TASK-208.6): snapshot field repo_size (object above repo_git_warning_mb, null at or below, absent before the first measure).
3. Integration: repo_too_large issue per agent; null, agent_removed, hello without the agent and entry removal clear it.
4. Tests both sides, docs/link.md, api.md, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (link revision 13, shared with TASK-208.6): ReposComponent.measure runs at start and in each hourly pass (after the repacks) and keeps the warning per code agent; on_size_change marks the agent in the link. Snapshot field repo_size: {git_mb, warning_mb} above repo_git_warning_mb, null at or below, absent before the first measure and for pipeline agents. The quiet-hour log line stays. The integration raises repo_too_large per agent; null, agent_removed, a hello without the agent and entry removal clear it. Tests: app test_code_repack (measure and changes), test_link (snapshot field); integration test_repairs (raise, clear, no-field, hello, entry removal). docs/link.md, api.md, changes/TASK-66.21.md.

2026-12-09 fix round. Merge with main: the snapshot field repo_size is now link revision 14 (TASK-219 took 13). Docs, constants, tests and the fragment say revision 14.
<!-- SECTION:NOTES:END -->
