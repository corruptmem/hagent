---
id: TASK-295.1
title: 'agent-cli: named sessions with one folder for each turn'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 17:42'
labels:
  - default-template
dependencies: []
parent_task_id: TASK-295
priority: high
type: feature
ordinal: 542000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A session has a folder in `/var/lib/agentd/sessions/<name>`: its facts, the shortened history that the model gets, a lock, and one folder for each turn with its input, its files, its steps and its large outputs.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each turn has a folder with the input as it came, the uploaded files, a complete JSONL file of its steps, and each large tool output as a file; the model gets the paths and can open a file again in a later turn
- [ ] #2 The present history becomes the session `main` with no loss, and an update that is cut in the middle goes on at the next start
- [ ] #3 A session can start as a fork of another one, at the end or at a named turn; a delete of the old session does not harm the fork
- [ ] #4 Only one process can use a session; a crash leaves the lock free and at most the last turn incomplete
- [ ] #5 Limits for one file and for the whole store hold; outputs go before inputs, sessions of sub-agents go after 30 days with no use, and `main` never goes by itself
- [ ] #6 File names from outside are safe, only root can read the store, and a failed download does not stop the turn
<!-- AC:END -->
