---
id: TASK-324
title: 'Default agent: a reply tool for models with no label for the answer'
status: Done
assignee: []
created_date: '2027-01-01 18:59'
updated_date: '2027-01-01 20:37'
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
- [x] #1 reply shows its text and files as a normal message; end_turn has no default; true ends the turn with no more model call
- [x] #2 A turn that ends with plain text and no reply still gives that text as the answer
- [x] #3 The text of reply streams in the chat when the provider streams the arguments
- [x] #4 A report compares Muse Ember 1.1 and GPT-6 Luna with and without the tool: forgotten calls, streaming, format, cost; the default follows the result
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The tool reply(text, files, end_turn) sends messages; each plain text is then a remark. On for Muse Ember 1.1, off for GPT-6 Luna, which keeps the label phase (17 tasks, 257 turns, 0.51 USD: Ember forgot the tool in 1 of 72 turns, Luna in 8 of 57). OpenRouter sends the arguments of Ember at the end, so a reply of Ember comes as a whole; with Luna the arguments stream. Reviewed by a second model, 10 findings fixed. Landed as 889cac35. On the playground Ember sent a message before its work and the result after it, and woke itself with waitpid when a command in the background ended. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
