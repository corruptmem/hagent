---
id: TASK-235
title: 'Knowledge embedding queue: small gaps from the review of TASK-231.6'
status: To Do
assignee: []
created_date: '2026-12-10 23:45'
labels:
  - knowledge
dependencies:
  - TASK-231.6
priority: low
ordinal: 332000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three nits of the review on 2026-12-10. N1: when the type budget refuses the text of an agent, the meter holds the type and the embedder renews the hold each 60 s, so the check after 30 minutes never runs (main has the same behaviour). N7: 'confirm: true' for a change of the model accepts each estimate, also one that grew after the dialog opened. N8: each type has its own query cache, so the same query with the same model can cost two times.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A refused text of an agent does not hold its whole type for longer than the normal check time
- [ ] #2 The confirmation of a model change names the amount that the operator saw, and a higher amount needs a new confirmation
- [ ] #3 The query cache is shared for one model, or the notes say why not
<!-- AC:END -->
