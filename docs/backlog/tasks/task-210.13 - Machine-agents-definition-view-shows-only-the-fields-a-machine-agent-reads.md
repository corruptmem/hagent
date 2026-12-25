---
id: TASK-210.13
title: 'Machine agents: definition view shows only the fields a machine agent reads'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 00:44'
updated_date: '2026-12-25 21:06'
labels:
  - machine
  - frontend
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 293000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On the VM (2026-12-10) the definition view of a machine agent shows many code and pipeline settings. The machine harness descriptor lists concurrency, models.cache_lifetime, on_failure, scheduling and tool_results as definition fields and hides only some code fields; all other common fields still show. A machine agent reads: name, brief (operator_instructions), HA scope, budget, chat model, machine resources (memory, CPU, disk), enabled. Review TASK-210 design (docs/design-machine.md) for the exact list.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The machine harness descriptor lists only the fields the machine harness reads; the definition view of a machine agent shows nothing else
- [x] #2 A test proves that each field the view shows for a machine agent is read by the machine harness
- [x] #3 The chat model shows on the machine screen and the operator can change it (review question 4)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Merge machine-deploy (TASK-210.12): it holds the /self change that reads models.chat.
2. Add shown_fields (a whitelist of exact paths or prefixes) to HarnessDescriptor and to GET api/harnesses.
3. MACHINE: shown_fields = the fields the machine path reads (name, kind, models.chat, inputs, outputs, tools.ha.*, peers.*, budget.daily_usd, concurrency, on_failure). Drop hidden_fields. Drop scheduling, tool_results and models.cache_lifetime from definition_fields.
4. Frontend showsField uses shown_fields when set. Test the machine rows exactly.
5. Backend test: one behaviour case for each shown field of the machine.
6. Machine screen: show the chat model and let the operator change it.
7. docs/api.md, changes/TASK-210.13.md, task notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10 build (branch machine-defview):
- Merged machine-deploy (TASK-210.12, commit d813458f) into this branch. Only that branch reads models.chat (GET /self lists the chat model first). Merge machine-deploy into main before this branch.
- New descriptor field shown_fields: a whitelist of exact row paths of the definition view. GET api/harnesses sends it; null for code and pipeline. The machine sets it and has no hidden_fields.
- The machine path reads: name, kind, models.chat, tools.ha.level, tools.ha.scope.*, tools.ha.services, inputs.entities, inputs.devices, outputs, peers.send_to, peers.accept_from, peers.max_depth, peers.max_per_hour, budget.daily_usd, concurrency.*, on_failure.*. Readers: GET /self, the HA path (agent_scope), the peer checks, the meter and the router.
- The machine no longer takes scheduling, tool_results or models.cache_lifetime. A stored value gets its default at the next load.
- The machine screen (Code tab) has a Chat model panel. A save is a definition change, so the app saves a machine version first.
- AC 1: test_harnesses_api.py; DefinitionView.test.tsx (machine rows equal shown_fields; no scheduling, cache_lifetime, tool_results, reasoning_effort, instructions or knowledge; no empty section). AC 2: test_machine_fields.py: one probe for each shown field, and a test that each shown field has a probe. AC 3: machineScreen.test.tsx (shows the model, saves a new one with base_version).
- Checks: touched pytest files (test_machine_fields, test_harnesses_api, test_machine_harness, test_code_runtime_migration, test_harness_reach, test_machine_versions, test_harness_imports, test_agents_api, test_changelog) pass; ruff and strict mypy on changed files pass; npm run check passes (690 tests).
- Not done: no UI run on the VM. Keep In Progress until the lead checks it after the merge.

Second merge of machine-deploy at 183ba54b (the fix-210.12 commits: S3, /self chat_model). After it, the touched pytest files pass (66) and npm run check passes (691). The first note named aea4658c; the first merge took 0066f151.

After review: added assist.enabled to the machine whitelist. The router reads it for each agent (_agent_refusal), and MachineHarness takes an Assist request as an invocation. Probe: assist_off versus None. Read-only GET of the VM agent: scheduling, tool_results and models.cache_lifetime hold the defaults, so the next load drops no operator value. test_machine_fields + test_harnesses_api: 44 passed; strict mypy passes; vitest definition + harnesses: 39 passed.

Fix round after the review (commit 205bc293, after a merge of main at c1bde9c9 and later):
- S1: .machine-screen has grid-template-columns: minmax(0, 1fr). Headless Chrome at 360 px: the versions section is 360 px wide, and the table scrolls inside .table-wrap. Without the rule, the section is 815 px wide. A vitest checks the rule.
- S2: MachineHarness.refusal refuses the source assist with machine_assist_unsupported. A machine definition loads with assist.enabled false (AgentDefinition._machine_assist). The view hides assist.enabled. Read-only GET on the VM: the one machine agent has Assist off.
- S3: the budget.daily_usd probe reads GET /self budget.daily_usd through a real meter with the app budget lookup.
- Question 4: the view hides peers.send_to (no /a2a yet).
- Question 6: design-machine 5.9 says that a model change from the machine screen removes reasoning_effort, and names the hidden fields.
- N2: the chat model panel shows a catalogue error. N3: no useMemo.
- Question 8: follow-up TASK-229.
- Checks: touched pytests 206 passed, ruff, strict mypy on changed files, npm run check (693 passed).

2026-12-25 backlog review at 6339f742. All criteria were checked. test_machine_fields.py, test_harnesses_api.py and DefinitionView.test.tsx pass. The code is in the live revision 78d11480. This review did not open the screen on the live system.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The definition view of a machine agent shows only the fields that the harness reads. A probe test covers each shown field.
<!-- SECTION:FINAL_SUMMARY:END -->
