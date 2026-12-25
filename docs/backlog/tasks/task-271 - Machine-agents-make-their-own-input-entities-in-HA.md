---
id: TASK-271
title: Machine agents make their own input entities in HA
status: Done
assignee:
  - '@claude'
created_date: '2026-12-25 21:59'
updated_date: '2026-12-25 22:58'
labels:
  - machine
  - integration
  - cli
dependencies: []
references:
  - docs/link.md
priority: high
type: feature
ordinal: 438000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator request of 2026-12-25. A machine agent makes its own controls in HA: buttons, switches, numbers, selects and texts, on its own HA devices. A person or an automation uses them, and the change reaches the agent through its inbox. Code agents had this (TASK-83). TASK-255.4 removed the app part with the code harness, and machine agents never had it. The integration and the link protocol still have their part. Without it, an agent needs a helper that a person makes by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent makes, changes and removes an input of each of the five kinds through the channel and hagent-cli; the entity appears on the agent device or on a managed device of the agent, and keeps its entity ID across restarts
- [x] #2 A change in HA makes one inbox item with the input, the value and the HA user, in the inbox that the input names; a test covers each kind
- [x] #3 The app stores the value; the agent reads it, and can set it without an item for its own change
- [x] #4 The app checks each value against the declaration and never trusts the integration; an agent cannot reach an input of another agent
- [x] #5 The limits on outputs also bound the inputs, and a fast series of changes cannot flood the inbox
- [x] #6 HA shows an error when the agent is off or its inbox refuses the change
- [x] #7 The UI shows the inputs of an agent with their values, and docs/link.md, docs/api.md and docs/design-machine.md describe them
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
**Parts**

1. App: the table `managed_inputs`, and the package `inputs/` (spec, store, component). The checks come from the removed code of TASK-83. The spec also takes `device` and `inbox`.
2. Channel: `GET /inputs`, `PUT` and `DELETE /inputs/<key>`, `POST /inputs/<key>/value`. A repeated `PUT` changes nothing and keeps the value. hagent-cli gets the noun `input`.
3. Link revision 20: the input field `device`, and the optional field `user_name` of the command `input`. An older integration ignores `device`, so the entity stays on the agent device. An older app ignores `user_name`.
4. Integration: an input goes on its managed device. It moves before HA removes a device.
5. UI: the /outputs panel shows the inputs in the card of their device. It has no form.
6. Documents, CHANGELOG fragment, tests.

**Merge rule**

- `select`, `number`, `text`, `switch`: a change merges into the item of the same input that waits in the same inbox. The item holds the newest value and person, and `count`. Reason: these inputs hold a state. Only the newest value matters, and a slider sends many values.
- `button`: no merge. Each press is one item with its person and its time. Reason: a press is an event. Two presses can come from two persons, and each one can matter.
- A change to the value that the input already has makes no item. Nothing changed.

**No press goes with no sign**

- The app checks the agent, the value, the rate and the room of the inbox before it takes a change. A refused change gives an HA error and does not change the stored value.
- After the app takes a change, its item enters the inbox also at the limit of 1000. The checks before it keep this overshoot small.
- Mode `restart` does not cancel an input item, as it does not cancel a message.

**Limits**

- `guardrails.max_outputs` counts outputs and inputs together.
- `guardrails.max_output_changes` bounds the changes from HA in 60 s, in a count of its own. Reason: a person who moves a slider must not stop the output writes of the agent. The writes of input values by the agent have a third count.
- `concurrency.queue_size` bounds the items of one inbox that the agent did not ack, as for each trigger.

**Differences from the direction in the brief**

- The router does not merge input changes. The lane of the router is free after the item is in the inbox, so the merge in the inbox is enough.
- The link gets `user_name`, because the app only knows the names of the persons who signed in to hagent.
- Export, copy and revert of a machine agent do not hold outputs, so they do not hold inputs. The agent sends its specs again at its start.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**Validation (2026-12-25)**

- App: 627 tests of the touched areas passed, then 116 tests of the backup, the inspection, the agents and the CLI routes. ruff and strict mypy are clean.
- Integration: 161 tests passed on HA 2026.10.4 and 21 on HA 2026.11.1. mypy is clean.
- hagent-cli: 48 Rust tests, clippy and rustfmt passed. 22 tests ran the program against the channel, with each of the five kinds.
- Web: eslint, tsc and prettier are clean. 45 tests passed. Screenshots of the panel at 390 px and 1440 px show no sideways overflow.
- The full `mise run check` did not run. The lead runs it after the merge.
- No test used a live HA. The tests of the app use a fake link client, and the tests of the integration use a fake app. The shared file `docs/link-messages.json` ties the two sides.

**Found on the way**

- `hagent-cli` sent a whole number of a decimal option as `40.0`. The app refuses this for the length of a text. The program now sends `40`.
- The noun `input` changed the suggestion for `hagent-cli inbox list`. A right noun now weighs more in the suggestion.
- The revision table of `docs/link.md` had no row for revision 19. The row is there now.

**Deployment**

- The app needs a deployment. The migration `20261225220729_managed_inputs` adds one table.
- The integration needs a copy to HA and a restart of HA. The operator must approve the restart. Without it, the inputs work on the agent device, and the item has no user name.

**Added after a review**

- The app now waits until the item is in the inbox before it answers HA (at most 5 s). Before, a press could get lost when the agent went off or the inbox failed just after the router took the change. HA showed success. A test covers both causes.
- 2354 app tests passed after this change (all `test_machine_*`, router, scheduler, link, CLI). 60 skipped.
- The integration from before this branch ran against a fake app of revision 20. The inputs were on the agent device, each change went out with no user name, and a refusal gave an HA error. This check was temporary and is not in the repository.

2026-12-25 lead: reviewed and merged (c3b7faa3). Full mise run check on main: exit 0. Not deployed and not tested with a live HA. The inputs work with the older integration, but only on the agent device and with no user name.

2026-12-25 lead: CORRECTION. The note above is wrong. The full mise run check on c3b7faa3 ended with exit 1: 1 app test failed, 5063 passed. The merge was pushed before this was seen. The task is open again until the check passes.

2026-12-25 lead: the failed test was test_default_components_serve_the_api: its list of the app components had no inputs component. The list has it now. Full mise run check with the fix: exit 0 in 118 s (app 5064 passed, 86 skipped; web 878; integration 161 and 21).

2026-12-25 22:57 UTC lead: deployed to the live app (7026562b). Both machines kept their base image and their processes. No agent was created from a published image yet, and no input was made with a live HA yet.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A machine agent makes buttons, selects, numbers, texts and switches in HA with the /inputs routes or hagent-cli input. Each change is one inbox item, or an error in HA. Waiting changes of one input merge to the newest value; button presses never merge. Verified with the fake HA link and the full check.
<!-- SECTION:FINAL_SUMMARY:END -->
