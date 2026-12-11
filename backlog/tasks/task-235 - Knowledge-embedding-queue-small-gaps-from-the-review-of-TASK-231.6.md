---
id: TASK-235
title: 'Knowledge embedding queue: small gaps from the review of TASK-231.6'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 23:45'
updated_date: '2026-12-11 23:49'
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
- [x] #1 A refused text of an agent does not hold its whole type for longer than the normal check time
- [x] #2 The confirmation of a model change names the amount that the operator saw, and a higher amount needs a new confirmation
- [x] #3 The query cache is shared for one model, or the notes say why not
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. N1: an embedding call of the queue that a budget refuses stores no hold. A refusal of the type budget skips only the texts of that payer in the drain. The drain then ends with the error, waits the normal retry time and does not complete a change of the model.
2. N7: confirm_estimate (cost_usd and texts of the estimate that the operator saw) takes the place of confirm. A higher cost gives 409 with the new estimate. Only confirm: true gives 400 confirm_estimate_required. The same rule applies to the move of a store. Change the UI and docs/api.md.
3. N8: check if an agent can see a hit through the time or the records. If yes, keep the caches apart and write the reason here.
4. A test for each fix that fails without it, docs and a fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
N1:
- A refused call of the embedding queue stores no budget hold (meter.call, hold=False). This also applies to the budget of the agent itself: that hold had the same fault. A refused search query still stores a hold, because it is a part of a turn.
- When the budget of the type refuses the texts of one payer, the drain skips only this payer and continues. It then ends with the error, as before: the next try comes after 60 s, and a change of the model does not complete. The type is a payer too, so a large document does not stop the texts of the agents.

N7:
- confirm_estimate (texts and cost_usd of the estimate) takes the place of confirm. The app compares the exact total cost. With an unknown price on both sides, it compares the number of texts. A price that appears or goes needs a new confirmation.
- Only confirm: true gives 400 confirm_estimate_required. The code is different from the 409 question, because the old UI would show the same dialog again and again.
- The move of a store to another type uses the same check and the same dialog, so it changed too.

N8: not shared, for this reason. The cache of a type holds the last 256 queries. A hit makes no request to the provider, so it is much faster than a miss. A code agent runs its own Python and can measure the time of knowledge.search. With a shared cache, an agent could test a text and find out that an agent of the other type asked it. A hit also adds no call record and no cost, and the prompt of a code agent shows its spend of today. To hide a hit, the app must wait and charge as for a miss, and then the cache saves nothing. The cost of an equal query is one short text. The agents of one type share their cache already; this task did not change that.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Refused embedding queue calls store no budget hold; a refused payer no longer blocks the others. A model or store change confirms the exact estimate the operator saw (confirm_estimate); a higher cost asks again; old clients get 400. Query cache stays per agent type: a shared cache leaks a timing signal (reason in docs/design.md). Released to the VM on 2026-12-11 (bbbf4e35, full check green: 7551 app tests, 1027 frontend, integration, machine agent).
<!-- SECTION:FINAL_SUMMARY:END -->
