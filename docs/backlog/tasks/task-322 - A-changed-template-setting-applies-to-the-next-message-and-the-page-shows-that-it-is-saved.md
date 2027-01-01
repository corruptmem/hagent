---
id: TASK-322
title: >-
  A changed template setting applies to the next message and the page shows that
  it is saved
status: Done
assignee: []
created_date: '2027-01-01 18:49'
updated_date: '2027-01-01 20:01'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 584000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator picks another chat model in the settings panel of an agent. hagent saves it, but the agent looks at the file only from time to time, needs two equal looks, ends its program and starts again after a wait that doubles with each change. So a message sent 5 seconds after the change still goes to the old model. During the save, the dropdown also shows the old value, and no text says that the change is saved. The operator concludes that it does not save.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A message that the operator sends after the save runs with the new chat model, effort and small model, with no wait for a new start
- [x] #2 Several changes in a row cause no growing wait and no lost or repeated work
- [x] #3 The dropdown shows the picked value at once, then says that it is saved; after a failed save it shows the old value and the error
- [x] #4 The default entry of the model and effort dropdowns in the message box names what it uses now and follows the setting
- [x] #5 All controls in the message box have the same height on a phone and on a desktop
- [x] #6 The fields of the settings panel look like the other fields of the UI, in light and dark
- [x] #7 An empty area of a chat or a log shows quiet centred text, and an empty list one quiet line, with no box and no dashed border
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The agent reads its settings at the start of each turn, and the app brings the files up to date before it gives an item. Default entry with the name of the model, equal heights in the message box, field styles in the settings panel, quiet empty states. Reviewed, 4 findings fixed. Landed as cd77801c. On the playground the message sent at once after each of 3 model changes used the new model (3 to 4 s). Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
