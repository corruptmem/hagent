---
id: TASK-322
title: >-
  A changed template setting applies to the next message and the page shows that
  it is saved
status: In Progress
assignee: []
created_date: '2027-01-01 18:49'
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
- [ ] #1 A message that the operator sends after the save runs with the new chat model, effort and small model, with no wait for a new start
- [ ] #2 Several changes in a row cause no growing wait and no lost or repeated work
- [ ] #3 The dropdown shows the picked value at once, then says that it is saved; after a failed save it shows the old value and the error
<!-- AC:END -->
