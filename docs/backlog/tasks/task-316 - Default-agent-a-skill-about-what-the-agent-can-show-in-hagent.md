---
id: TASK-316
title: 'Default agent: a skill about what the agent can show in hagent'
status: Done
assignee: []
created_date: '2027-01-01 01:45'
updated_date: '2027-01-01 02:39'
labels:
  - template
dependencies: []
priority: medium
ordinal: 578000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent did not know its own user interface. It did not know what the chat can show, and it searched the help for A2UI and MCP Apps. Add a built-in skill that tells at a high level what exists, when to use which, and what does not exist. The agent reads the public documents for the details of a format.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The skill names each surface with its use: text and Markdown of the chat, pictures and files, steps, questions, pins and notices, controls in the message box, pages and header links, entities in Home Assistant
- [x] #2 It says truly what the present version cannot do, and the text changes together with the feature
- [x] #3 It is short, it points to hagent-cli help for the commands, and it repeats no text of another skill
- [x] #4 The agent checks that a thing shows before it says that it shows
- [x] #5 The operator can switch it off like each other skill
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The built-in skill show-in-hagent tells what the chat, the pages and the header can show, when to use which, and what does not exist. The panels (TASK-270) and the views (TASK-317) change it when they land. Landed as ab3b8274. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
