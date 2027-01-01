---
id: TASK-306
title: 'Default agent: text and tool calls appear in the order of the work'
status: Done
assignee: []
created_date: '2027-01-01 00:51'
updated_date: '2027-01-01 02:49'
labels:
  - template
dependencies: []
priority: medium
ordinal: 568000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent joins all texts of a turn into one message and posts it at the end. So the chat shows all tool calls first and then one long reply with repeated remarks. The text before a tool call becomes a message of its own, before the call. Only the last message is the answer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 In a chat turn with text, call, text, call, text, the chat shows the five parts in this order, live and after a reload
- [x] #2 Only the last message is the answer of the item: a turn gives one notification and one unread answer
- [x] #3 A room still gets at most one message for each turn, and an answer to another agent or to a caller is one complete text
- [x] #4 A stop, a crash and a repeated item give no doubled and no lost text
- [x] #5 The history for the model stays as it is
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The chat shows the text and the tool calls of a turn in the order of the work. Only the last message is the answer. After an uncertain write the agent reads the draft back or repeats the post with the same key, and a repeated attempt posts no remark again. Two independent looks; all findings are fixed. Landed as bc08fb95, later fixes with TASK-310 as d8979640. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
