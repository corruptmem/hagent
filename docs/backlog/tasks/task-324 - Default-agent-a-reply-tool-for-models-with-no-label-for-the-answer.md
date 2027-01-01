---
id: TASK-324
title: 'Default agent: a reply tool for models with no label for the answer'
status: In Progress
assignee: []
created_date: '2027-01-01 18:59'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 586000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Most APIs do not mark which text is the answer. A tool reply(text, files, end_turn) makes it explicit: end_turn is required, false shows a message and the work goes on, true ends the turn. With the tool, each plain text is a remark. The agent selects the way for each model. A comparison with real models decides which models get the tool.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 reply shows its text and files as a normal message; end_turn has no default; true ends the turn with no more model call
- [ ] #2 A turn that ends with plain text and no reply still gives that text as the answer
- [ ] #3 The text of reply streams in the chat when the provider streams the arguments
- [ ] #4 A report compares Muse Ember 1.1 and GPT-6 Luna with and without the tool: forgotten calls, streaming, format, cost; the default follows the result
<!-- AC:END -->
