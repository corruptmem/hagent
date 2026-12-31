---
id: TASK-296
title: A new agent starts with openai/gpt-6-luna in place of openai/gpt-5-mini
status: Done
assignee: []
created_date: '2026-12-31 02:52'
updated_date: '2026-12-31 03:00'
labels: []
dependencies: []
priority: medium
type: enhancement
ordinal: 547000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A new machine agent gets the built-in first offer of the app, openai/gpt-5-mini (August 2025). It is old, and gpt-6-luna is cheaper with a longer context. The operator approved a change on 2026-12-31, after a comparison of price and quality in the scenes of the default agent. The older release keeps its default in the revert file.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A comparison of both models in the scenes of the default agent, with quality and cost, supports the choice
- [x] #2 The first offer of a new agent is openai/gpt-6-luna when allowed_models permits it; an existing agent keeps its model (tests)
- [x] #3 docs/api.md, docs/design-machine.md and the playground README name the new default
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Landed as e945d421; the full check passes. OpenAI no longer serves gpt-5-mini (model_not_found on 2026-12-31), so it could not run in the comparison. 14 scenes, 5 tries each, low effort: gpt-6-luna as expected in 63 of 70 tries for 0.03 USD, gpt-6.1-terra in 70 of 70 for 0.18 USD. Luna missed a useful fact (news-for-job, 3 of 5) and said too much with two agents (duo-all-one, 4 of 5). Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
