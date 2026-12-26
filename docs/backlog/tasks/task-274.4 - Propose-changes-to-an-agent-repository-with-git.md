---
id: TASK-274.4
title: Propose changes to an agent repository with git
status: To Do
assignee: []
created_date: '2026-12-26 03:26'
labels: []
dependencies: []
parent_task_id: TASK-274
type: feature
ordinal: 445000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An outside program clones a registered repository and pushes a branch. The agent gets a message, reads the proposal through its channel, and merges it or not. The app never writes into the machine.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 git clone and git push of a proposal branch work with a token and with the sign-in
- [ ] #2 A push to main, another ref, a delete and a push over the limit are refused
- [ ] #3 The agent gets one message for each proposal and fetches it with hagent-cli
- [ ] #4 The page and the program see if the proposal is merged
<!-- AC:END -->
