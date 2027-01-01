---
id: TASK-316
title: 'Default agent: a skill about what the agent can show in hagent'
status: In Progress
assignee: []
created_date: '2027-01-01 01:45'
updated_date: '2027-01-01 01:46'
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
- [ ] #1 The skill names each surface with its use: text and Markdown of the chat, pictures and files, steps, questions, pins and notices, controls in the message box, pages and header links, entities in Home Assistant
- [ ] #2 It says truly what the present version cannot do, and the text changes together with the feature
- [ ] #3 It is short, it points to hagent-cli help for the commands, and it repeats no text of another skill
- [ ] #4 The agent checks that a thing shows before it says that it shows
- [ ] #5 The operator can switch it off like each other skill
<!-- AC:END -->
