---
id: TASK-271
title: Machine agents make their own input entities in HA
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-25 21:59'
updated_date: '2026-12-25 22:30'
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
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Machine agents make buttons, selects, numbers, texts and switches in HA through the channel routes /inputs and hagent-cli input. Each change in HA becomes one inbox item with the value and the HA user, or an HA error. The limits of the outputs bound the inputs. The /outputs panel shows them read-only. Link revision 20 adds the device of an input and the name of the user. Verified with the app tests (2354 passed), the integration tests on HA 2026.10.4 (161) and 2026.11.1 (21), the hagent-cli tests (48 Rust, 22 against the channel), 45 web tests, and the type and lint checks. Not verified: the full mise run check, and a live HA.
<!-- SECTION:FINAL_SUMMARY:END -->
