---
id: TASK-31.2
title: 'Manage tool group: change tools'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-21 23:57'
labels:
  - app
  - frontend
dependencies: []
parent_task_id: TASK-31
priority: medium
type: feature
ordinal: 33000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The change tools of the `manage` group change agents, rules, stores and settings directly. The standard approval flow (design section 7, task-16) decides which calls need approval first. There is no separate proposal system.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Change tools exist for: create, edit, copy, turn on or off and delete an agent; create, edit, turn on or off and delete rules, schedules and subscriptions of any agent; create and edit knowledge stores and files; change installation settings
- [ ] #2 Each change tool validates its arguments with the same validation as the management API and returns the validation error to the agent on failure
- [ ] #3 Each change runs through the same service code as the management API; the new version or settings change records the acting agent and, for an approved call, the approver
- [ ] #4 `approval.tools` can name each manage change tool, or `manage.*`, and the standard approval flow applies: the call waits for approval, the runtime checks again after accept and fails with `approval_stale` if the target changed
- [ ] #5 The approval request of a manage change holds a diff against the current state (definition diff, rule diff, settings change), and the approval screens show it
- [ ] #6 The scope check refuses each change tool for an agent without the `manage` group, and a test proves that such a call never changes data (out-of-scope test)
- [ ] #7 Tests cover each change tool, validation errors, the approval flow with a diff, the stale check and the refusal; tests do not need a live HA or a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration 0901: approval_requests.diff column; manage_changes table (acting agent, tool, target kind/id/version, settings history id, approval request id, approver). 0901 runs before 1002, so it cannot alter app_settings_history.
2. Executor: authorize maps StoreError to its code and message. After an accepted approval, Tool.recheck runs (stale -> approval_stale). ApprovalOutcome carries request_id and approver; the executor passes them to run through Prepared. The approval service also runs the recheck hook and notes the reason on the row.
3. Prepared.diff -> approval_requests.diff -> ApprovalRecord.to_json and chat approvals. The notification summary gets the target IDs only.
4. tools/manage.py: ManageWriter protocol (prepare/apply), ToolEnv.manage_writer. Change tools: create/update(merge patch)/copy/set_enabled/delete agent; create/update/set_enabled/delete rule, schedule, subscription of any agent (SPEC_CHECKS against a target-agent context); create/update store; write file (create or whole-text put with base version); change settings (no API keys). Plus a paged full-text read (definition field, file). writes=True, audited=True. Payload is a frozen, deep-copied result; diff from that payload.
5. manage/writer.py: implementation with AgentService, the scheduler state store, KnowledgeService and SettingsService; shared handler bodies with the management API where they differ; CAS on base tokens; records in manage_changes.
6. Frontend: diff view in the approval card and the approval screen.
7. Tests: each tool, validation errors, approval flow with diff, frozen payload, stale check, self-weakening change held, out-of-scope test per tool, writer isolation of read tools.
8. Docs: design sections 7 and 8, api.md. Merge impl2, mise run check, notes, report.
<!-- SECTION:PLAN:END -->
