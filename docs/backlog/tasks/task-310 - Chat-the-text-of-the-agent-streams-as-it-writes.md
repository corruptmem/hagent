---
id: TASK-310
title: 'Chat: the text of the agent streams as it writes'
status: In Progress
assignee: []
created_date: '2027-01-01 01:20'
updated_date: '2027-01-01 01:20'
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
- [ ] #1 The text of a reply appears within about half a second after the first words come from the model, and grows several times each second
- [ ] #2 A short remark before a tool call streams too, and stays one message
- [ ] #3 The stream costs no more database writes than today, and does not use up the limit of posts
- [ ] #4 The view keeps its place when the person scrolled up, and nothing jumps when the text is final
- [ ] #5 An older agent or app works as today. A lost connection ends with the whole text
<!-- AC:END -->
