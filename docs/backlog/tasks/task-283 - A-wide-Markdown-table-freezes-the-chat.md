---
id: TASK-283
title: A wide Markdown table freezes the chat
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 13:58'
updated_date: '2026-12-29 17:46'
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
- [x] #1 A message with such a table shows in less than one second, and the text of the table stays readable
- [x] #2 Normal tables look the same as before
- [x] #3 A test covers a table with 1,000 columns
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Landed 97dc6cb7. One render of a message shows at most 4,096 table cells; a larger table shows as its text. The table of 1,000 columns shows in 54 ms (Chromium). The patterns for headings and lists no longer take seconds on many spaces with a Unicode line separator. Known limit: the bound is for each message, so 100 messages with tables at the bound take about 8 s.
<!-- SECTION:FINAL_SUMMARY:END -->
