---
id: TASK-31.1
title: 'Manage tool group: read tools'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-11-21 21:24'
updated_date: '2026-11-21 23:49'
labels:
  - app
dependencies: []
references:
  - app/src/hagent_app/tools
parent_task_id: TASK-31
priority: medium
type: feature
ordinal: 32000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A new tool group `manage` gives an agent read access to the management data of the installation. It is the base of the admin agent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The `manage` group has read tools for: agent definitions, versions and diffs; rules with statistics, backtests and trials; schedules and subscriptions; invocations and traces; history of any agent; knowledge stores, items and search; audit log; approvals; cost reports; installation settings with API keys masked; the HA catalogue (entities, areas, devices, services)
- [x] #2 The group is off by default in every definition; the scope check refuses each manage tool for an agent without the group, and a test proves that such a call never reads the data (out-of-scope test)
- [x] #3 Each tool returns data in a compact form with size limits, as the other tools do; the audit log records each call
- [x] #4 Tests cover each tool and the refusal; tests do not need a live HA or a provider API
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Definition: add tools.manage (bool, default false) and 'manage' to TOOL_GROUPS, so approval.tools accepts manage, manage.* and manage.<tool>.
2. Executor: a Tool class flag 'audited'; the executor writes an allowed audit row (pending, then ok/error) for each audited call, as it does for HA changes. Manage tools set it, so the audit log records each manage call. Denials are recorded as before.
3. ManageReader protocol in tools/manage.py (read methods only), and the manage read tools: agents (list, get, versions, version, diff), rules (list, get with stats, version, backtests, backtest, trials), schedules and subscriptions, invocations and trace, history search and read turn of any agent, knowledge stores, items, read and search, audit log, approvals (list, get), cost report, settings with masked keys, HA catalogue (entities, areas, devices, services). Each list takes a capped limit; results are compact, with clipped long text and a truncated flag.
4. The concrete reader (tools/manage_reader.py or a module outside tools/) reuses the service code of the management API: AgentReader (extended with versions and diff, read-only), backtest store and rule store, inspection queries plus its secret redaction, TurnHistory, KnowledgeService, ApprovalService, a shared settings view function (factored out of SettingsApi) and the catalogue build function. No definition writer reaches the tools. Wire it in default_components through ToolsComponent.manage -> ToolEnv.manage.
5. Tests: each tool against fakes/real services on a temp DB; out-of-scope test (agent without manage: tool_off, reader never called, denial audited); limits; audit rows; key values never in output; approval refs.
6. Frontend: Manage tools checkbox with help text, type and TOOL_GROUPS update, Checkbox help prop.
7. Docs: design section 8 (manage group), api.md definition tools and approval refs.
8. Merge impl2, mise run check, notes, report to t3.

9. Review follow-up: charge history search to the searching agent; seeded detail tests; more flag in place of a limit+1 total; drift tests for choice lists and the secret list.

10. Fix: Changes to HA view lists only calls that change HA (view=changes).
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implementation:
- Definition: tools.manage (default false). TOOL_GROUPS has 'manage'. approval.tools accepts manage, manage.* and manage.<tool> when the group is on.
- Tools: app/src/hagent_app/tools/manage.py has 25 read tools and the ManageReader protocol (read methods only). The executor refuses each tool with tool_off when the group is off, before any read.
- Reader: app/src/hagent_app/manage/reader.py (ManageComponent, registered in default_components). It reuses AgentReader (versions, version and diff moved there; AgentService delegates), the agents API JSON forms, the rule store, the backtest store functions, the inspect queries, TurnHistory, KnowledgeService, ApprovalService, settings_view (factored out of SettingsApi) and CatalogComponent.catalog().
- Secrets: each result goes through redact first (link secret, API key values, approval action IDs and tags), then fit (clip text, then cut the largest list) below 7000 characters. Settings show the masked key hint only.
- Audit: Tool.audited. The executor writes the audit row before an audited call and stops the call if the write fails.
- Billing: history search takes charge_agent_id. manage.search_history charges the agent that searches. memory.search is unchanged.
- UI: Manage tools checkbox with help text. Checkbox takes a help prop.
- Docs: design section 8 (manage group, audit), api.md (tools.manage, approval refs, audit log).

Findings for the security review:
- The running app links the wired ToolEnv to AgentService before this task: HARegistry listener -> KnowledgeComponent -> ToolsComponent -> call observer -> SchedulerComponent -> ... -> RouterComponent -> LinkComponent -> AgentService. test_tools_no_writer walks an unwired ToolsComponent, so it does not see this path. A full object walk from ManageComponent finds the same path through KnowledgeComponent. The manage tools call the reader only through ManageReader (read methods only); a test checks the protocol and the direct handles of the reader.
- The reader reads the link secret from its file on start (load_or_create_secret), so that it does not hold LinkComponent.
- The catalogue tool returns entity states, as api/ha/catalog does, whatever the ha level.

Open items (proposals, no tasks created):
- The Inspect tab 'Changes to HA' now also lists manage calls (allowed, level manage). An admin chat fills it with reads. Proposal: filter level manage in that tab, or add a filter.
- Task-31.2: get_agent and get_version clip long instructions to 2000 characters or less, with a cut marker. A change tool must not write back clipped text. Proposal: a paged or full-field read for long definition fields.
- The approval picker offers manage and manage.*; a single tool ref needs custom text entry (the picker accepts it).

Fix request from the lead (Changes to HA view):
- The audit route takes view=changes. In that view, a permitted row stays only if its tool changes HA (HA_CHANGE_TOOLS in tools/executor.py: ha.call_service, ha.admin_change). Denied calls stay. The full audit log (view=all, the default) still holds manage calls.
- The Changes to HA tab sends view=changes. api.md and design section 7 describe the view.
- Evidence: test_inspect.py::test_changes_view_lists_only_calls_that_change_ha and the updated Others.test.tsx. mise run check passes (1306 app tests, 167 frontend tests).
- The object-graph finding (item 1) stays a note for the security review of task-31.2.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the manage tool group (off by default) with 25 read tools that cover every item of AC #1. The tools read through a read-only ManageReader. The app implements it with the service code of the management API. Each result is redacted (API keys, link secret, approval action IDs), then fitted below 7000 characters, and the audit log records each call. An agent without the group gets tool_off before any read. Evidence: app/tests/test_manage_tools.py (31 tests: each tool against the running app with seeded data, out-of-scope spy, secrets in knowledge, turns, traces and settings, size limit, audit rows, history billing, approval refs) and the manage cases in test_tool_executor.py. mise run check passes (1305 app tests, 167 frontend tests, integration tests). Left In Progress for the lead review.
<!-- SECTION:FINAL_SUMMARY:END -->
