---
id: TASK-310
title: 'Chat: the text of the agent streams as it writes'
status: Done
assignee: []
created_date: '2027-01-01 01:20'
updated_date: '2027-01-01 02:49'
labels:
  - template
  - ui
  - app
dependencies: []
priority: medium
ordinal: 572000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The chat shows a growing text only from 400 characters on, and at most once each second. So a normal answer appears all at once. Show the text of an agent from its first words and let it grow smoothly.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The text of a reply appears within about half a second after the first words come from the model, and grows several times each second
- [x] #2 A short remark before a tool call streams too, and stays one message
- [ ] #3 The stream costs no more database writes than today, and does not use up the limit of posts
- [x] #4 The view keeps its place when the person scrolled up, and nothing jumps when the text is final
- [x] #5 An older agent or app works as today. A lost connection ends with the whole text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
AC 3: a text under 400 characters costs 2 database writes (draft and final), before it was 1. Long texts cost far fewer. The orchestrator accepted this.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The text shows from the first 2 to 6 words and grows about 7 times a second, short remarks too. The live text is in the memory of the app and goes to the database each 5 seconds and at the end. Only the new part goes to the page, with a revision and after the filter of secrets. An independent review found 8 points; all are fixed. Landed as d8979640. Not live. Not checked: a real model, many agents under load, an old page with a new app.
<!-- SECTION:FINAL_SUMMARY:END -->
