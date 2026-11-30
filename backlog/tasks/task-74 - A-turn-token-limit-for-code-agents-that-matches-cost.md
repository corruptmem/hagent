---
id: TASK-74
title: A turn token limit for code agents that matches cost
status: To Do
assignee: []
created_date: '2026-11-30 00:31'
labels:
  - code-first
dependencies: []
priority: medium
ordinal: 113000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live 2026-11-30: code agent turns end at turns.max_tokens (default 2,000,000) after about 70 model requests, although such a turn costs about 0.30 USD, because the limit counts cached input in full (89 % of the tokens were cache reads). Porting turns stop half-way. Options: count cache reads at a fraction (for example their price ratio), or limit by the cost of a turn (turns.max_usd) next to the daily budget, or raise the default. The operator raised it to 8,000,000 on the three live code agents by hand.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A long porting turn that costs well under the daily budget is not stopped by the token limit, and a test proves it
- [ ] #2 A runaway turn still stops, and a test proves it
<!-- AC:END -->
