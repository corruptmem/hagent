---
id: TASK-299.2
title: >-
  Message to the agent when origin moves, and plain branches in place of
  proposals
status: Done
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 18:45'
labels: []
dependencies:
  - TASK-299.1
parent_task_id: TASK-299
priority: high
ordinal: 557000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent hears about new commits and new branches. A branch that a connected program pushes through hagent is a plain branch of origin. This replaces the proposals feature of TASK-274.4, which goes away (decision of the user, 2026-12-31).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 When main of the remote moves by another writer, the agent gets one inbox message with the new commits. Its own push gives no message. Many commits in a short time give one message
- [x] #2 Commit texts in the message are marked as data, not as instructions
- [x] #3 A connected program with the permission to propose pushes a branch through hagent, and the agent sees it as a branch of origin and gets one message. It cannot push main, and it reaches only the agents of its access
- [x] #4 One program cannot change or delete the branch of another program or of the agent
- [x] #5 The agent can delete a branch of origin with git push origin --delete, but not main
- [x] #6 The proposals are gone: states, bundle files, hagent-cli proposal, hagent-remote proposals, the list in the settings, their routes and tables. The migration loses no open proposal: each becomes a branch
- [x] #7 Before it goes live: a check shows that no live agent uses the proposal commands
- [x] #8 The skills for connected programs (TASK-298) and the skills and instructions of the default agent describe the way with origin. The default agent sets up origin for /srv/agent
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A branch that a connected program pushes is a plain branch program/<name>/<branch> of the origin of the agent. The agent gets one message for new commits of others on main and for new branches. The proposals are gone: states, bundles, commands, routes, the list in the settings; open ones become branches at the update. 1,500 lines of tests less. Checked on 2026-12-31, read-only: no file of the two live agents uses the old commands. Two reviews by another company's model, 3 MUST, all fixed. Landed as 6f7c0140. Not live. Before the update: back up the whole data folder, not only the database. Not checked: the start of agent-origin.service in a machine (part of TASK-299.3).
<!-- SECTION:FINAL_SUMMARY:END -->
