---
id: TASK-31.2
title: 'Manage tool group: change tools'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-22 00:50'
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
- [x] #1 Change tools exist for: create, edit, copy, turn on or off and delete an agent; create, edit, turn on or off and delete rules, schedules and subscriptions of any agent; create and edit knowledge stores and files; change installation settings
- [x] #2 Each change tool validates its arguments with the same validation as the management API and returns the validation error to the agent on failure
- [x] #3 Each change runs through the same service code as the management API; the new version or settings change records the acting agent and, for an approved call, the approver
- [x] #4 `approval.tools` can name each manage change tool, or `manage.*`, and the standard approval flow applies: the call waits for approval, the runtime checks again after accept and fails with `approval_stale` if the target changed
- [x] #5 The approval request of a manage change holds a diff against the current state (definition diff, rule diff, settings change), and the approval screens show it
- [x] #6 The scope check refuses each change tool for an agent without the `manage` group, and a test proves that such a call never changes data (out-of-scope test)
- [x] #7 Tests cover each change tool, validation errors, the approval flow with a diff, the stale check and the refusal; tests do not need a live HA or a provider API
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

9. Review follow-up: target-agent version in every item base token; a failed change record does not hide the change; refuse [redacted] text; docstrings of the gate; AST guard; tests for each tool ref, item and file stale cases.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Change tools (tools/manage_change.py, 13 tools): create, update (merge patch), copy, set_enabled and delete an agent; create, update, set_enabled and delete a rule, schedule or subscription of any agent; create and update a store; write a file (create, or whole text with base_version); change settings (no API keys). manage.read_text (tools/manage.py) reads a long definition field or file in full, page by page (the 31.1 clipping note).
- Plan and apply: authorize asks ManageWriter for a ChangePlan (frozen JSON text of the result, base token, diff). run applies the same plan. The writer (manage/writer.py, ManageWriterComponent) uses AgentService, the self-tool state store, KnowledgeService and the settings API code (apply_settings_change, now shared with PATCH api/settings). Item specs pass SPEC_CHECKS against a context of the target agent.
- Approval: Prepared.diff goes to approval_requests.diff (migration 0901), ApprovalRecord.to_json and chat approvals. Prepared.recheck runs after an accept, in the approval service (notes the row) and in the executor (any gate). ApprovalOutcome carries request_id and approver; the executor passes them to run. The notification shows only the target kind and hex ID.
- Records: manage_changes (0901) holds actor agent, invocation, tool, target, new version, settings history entry, approval request and approver. 0901 cannot alter app_settings_history (1002 creates it later), so the table links to it. Settings history also records actor kind agent.
- Executor: authorize maps StoreError to its code and message (validation errors reach the agent).
- Refusals: text with a cut marker or the [redacted] placeholder (clipped_text), no_change, change_too_large (diff over 400000 characters; the diff is never clipped).
- UI: ChangeDiff in the chat approval card and the approval screen; approval tools picker lists each change tool, with help text on the self-protection rule (t3 answer b). Manage tools help text updated.
- Docs: design sections 7 and 8, api.md (approval diff, change tool names, settings actor).
- t3 answers: (a) API keys excluded; (b) normal flow only, documented.

Evidence: app/tests/test_manage_changes.py (45 tests), out-of-scope cases in test_tool_executor.py, AST guard in test_tools_no_writer.py, Chat.test.tsx and Others.test.tsx diff tests. mise run check passes after merge of impl2 (1422 app tests, 173 frontend tests, integration tests).

Findings for the security review:
- Item changes (rule, schedule, subscription), store updates, copy, enable and delete re-check the base token just before the write, with no compare-and-swap in one transaction. Agent update and file write use the service base version in the write transaction.
- The settings stale check and the history(1) lookup of the entry ID run outside the settings lock.
- The manage_changes row is written after the change, not in its transaction. A failed record is logged and the result has change_id null (test_a_failed_record_does_not_hide_the_change).
- Approval request rows and audit rows hold the full payload: whole definitions and file text up to 200000 characters.
- Some errors appear only at apply time (name_conflict, private_store_in_use, a taken store name). An approver can accept a change that then fails.
- A gate that returns True gives no approval_id; a conflict then maps to version_conflict, not approval_stale.
- Change tool results do not go through redact or fit. They are small (IDs, versions, store data).
- The [redacted] refusal also blocks content that holds that literal text.
- An agent with approval on tool X but not on manage.update_agent can remove X from its own approval list without approval (t3: accepted, documented).

Review-31 fixes (all six, each with a regression test in test_manage_changes.py unless named):
- M1: the base-token check and the write now run in one database step. Items: a guard (tools.stores.Guard) runs in the write transaction of the rule store and the scheduler (create runs the guard in the same database call as the insert; the database runs one call at a time). Agent copy, on/off and delete take base_version (and expect_enabled) in the store transaction. Store update takes expected fields in its transaction. Settings: SettingsService.update(expected=...) checks under its lock and returns the history row ID (this also closes the history(1) race). Tests: test_parallel_changes_to_one_target_do_not_both_run (rule, schedule, settings, store, agent), test_two_held_changes_of_one_item (second accept -> approval_stale). The review probe test_probe_race.py now shows one ok and one version_conflict/approval_stale in each case.
- L1: unified is a list of diff lines with no line break in an item; a change of the final line break gets a marker line. UI: header lines are the first two items only. Tests: test_unified_lines_keep_an_added_line_apart, ChangeDiff.test.tsx.
- L2: flatten_paths (agents/store.py) makes a mapping with a dotted or empty key one value; the definition diff and the manage diff share it. Tests: test_diff_paths_are_unambiguous, test_create_agent_diff_shows_each_schema_key.
- L3: SettingsComponent.secret_values() lists the HA token and every API key (stored, environment, options, also shadowed). Inspect and the manage reader use it. Test: test_reads_redact_the_ha_token_and_a_shadowed_key.
- N1: KnowledgeComponent gets a RegistryHandle, not ToolsComponent. The router gets DefinitionChecker (only the cache table), not a method of AgentsComponent. The link component gets AgentSwitch (on/off only), not AgentService. test_tools_no_writer walks the wired graph of default_components(): no tool env field reaches AgentService except through ManageWriterComponent (control included).
- N2: the notification shows the agent name with only letters, digits, spaces, _ and - (40 characters). Test: test_notification_shows_a_safe_agent_name.
- Also: the manage plan step now runs the outside definition check of AgentService (cache lifetime table, from impl2), so that error comes before the approval.
mise run check passes after the impl2 merge (1429 app tests, 175 frontend tests, integration tests).
<!-- SECTION:NOTES:END -->

## Comments

<!-- COMMENTS:BEGIN -->
author: @claude
created: 2026-11-22 00:23
---
Proposals (no tasks created): (1) show the actor and approver from manage_changes in the Versions screen and the settings history; (2) compare-and-swap for item changes and store updates in the store write transaction; (3) write the manage_changes row in the same transaction as the change; (4) a size limit for request JSON in approval and audit rows of large file writes.
---
<!-- COMMENTS:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added 13 manage change tools (agents, rules/schedules/subscriptions of any agent, stores, files, settings without API keys) and manage.read_text. Each tool makes a frozen change plan with the service code and validation of the management API, then applies exactly that plan. A held call stores the diff (approval_requests.diff, migration 0901); the chat card and the approval screen show it. After an accept, the base token is checked again (approval_stale). manage_changes records the acting agent and, for an approved call, the approval request and approver. A change that removes the caller's approval is held by the current definition and takes effect only after the accept. Evidence: test_manage_changes.py (45 tests), out-of-scope cases in test_tool_executor.py, AST guard in test_tools_no_writer.py, vitest diff tests. mise run check passes (1422 app, 173 frontend, integration). Left In Progress for the lead review.
<!-- SECTION:FINAL_SUMMARY:END -->
