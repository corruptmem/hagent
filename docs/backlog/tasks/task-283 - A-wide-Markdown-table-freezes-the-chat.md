---
id: TASK-283
title: A wide Markdown table freezes the chat
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 13:58'
updated_date: '2026-12-29 17:23'
labels:
  - web
dependencies: []
priority: medium
type: bug
ordinal: 460000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A Markdown table of about 4,000 characters with 1,000 columns freezes the page for more than 25 seconds; 300 columns take 3.3 seconds. Each short row gets a cell for each column of the header. An agent can send such a table today, and the chat freezes again each time a person opens it. The review of TASK-270.1 measured this with the Markdown component alone, not in the live chat.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A message with such a table shows in less than one second, and the text of the table stays readable
- [ ] #2 Normal tables look the same as before
- [ ] #3 A test covers a table with 1,000 columns
<!-- AC:END -->
