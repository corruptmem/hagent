---
id: TASK-208.6
title: HA repair issue names the spent harness budget
status: In Progress
assignee: []
created_date: '2026-12-09 05:33'
updated_date: '2026-12-09 10:26'
labels: []
dependencies: []
parent_task_id: TASK-208
priority: medium
ordinal: 277000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-208.4 each harness has its own daily budget, and the model calls of no agent have the budget no_agent_daily_budget_usd. The HA repair issue installation_budget_spent still fires for one spent harness budget, but its text says that no agent makes model calls and tells the operator to raise the installation budget. Both statements are false now. When two harness budgets are spent, the issue shows the numbers of the first one only. A spent no-agent budget reaches HA in no form. The link keeps scope installation, so the integration needed no change in TASK-208.4 (docs/link.md, field harness of the link item).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A spent harness budget gives an HA repair issue that names the harness and its budget, and says that the agents of the other harnesses continue
- [ ] #2 Two spent harness budgets give one issue each, or one issue that names both, with the numbers of each
- [ ] #3 A spent no-agent budget gives an HA repair issue
- [ ] #4 Integration tests cover each case; the link protocol in docs/link.md states the fields
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Meter.installation_spent: the spent budget of each harness with an agent (and the default harness) and of the calls of no agent (scope no_agent).
2. Link revision 13 (shared with TASK-66.21): hello field and message installation_budgets; the refresher sends the list when it changed, after a run, a settings change and each tick.
3. Integration: one issue per spent harness budget (harness_budget_spent, names the harness, says the other harnesses continue) and one for no_agent (no_agent_budget_spent). With the list, the snapshot installation items raise no issue and the old single issue goes. Older apps keep revision 5 behaviour.
4. Tests both sides, docs/link.md, shared fixture, changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (link revision 13, one bump shared with TASK-66.21): Meter.installation_spent lists the spent budget of each harness that has an agent, of the default harness and of the calls of no agent (new scope no_agent). The link sends it as the hello field installation_budgets and as the message of the same name when the list changed: the refresher checks after each invocation end, settings change and tick (300 s). The integration raises harness_budget_spent per harness (names the harness and its numbers, says the other harnesses continue) and no_agent_budget_spent. With the list, the snapshot installation items raise no issue and the old single installation issue goes; an app before revision 13 keeps the old behaviour. Tests: app test_link (hello, message, no repeat, read failure), test_providers_budget (installation_spent); integration test_repairs (one harness, two harnesses with their numbers, no_agent, upgrade from the old issue). docs/link.md, shared fixture, changes/TASK-208.6.md.

2026-12-09 fix round. Merge with main: TASK-219 took link revision 13 (database size), so installation budgets and repository size are link revision 14 (protocol, docs/link.md with a history row, link-messages.json, integration const, tests, fragments). Review S2: the app resets its sent list after a hello without installation_budgets and checks again soon; the integration switches to the list on an installation_budgets message after such a hello and removes the single installation issue. Tests: test_link (the next good read sends the list), test_repairs::test_a_message_after_a_hello_without_the_list_replaces_the_old_issue.
<!-- SECTION:NOTES:END -->
