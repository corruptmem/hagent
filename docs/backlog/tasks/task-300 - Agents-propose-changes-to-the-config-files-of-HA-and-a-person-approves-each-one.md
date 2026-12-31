---
id: TASK-300
title: >-
  Agents propose changes to the config files of HA, and a person approves each
  one
status: In Progress
assignee: []
created_date: '2026-12-31 13:47'
updated_date: '2026-12-31 13:53'
labels: []
dependencies: []
priority: high
ordinal: 559000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent can read the YAML config files of HA when the operator allows it, and propose a change of one or more files. A person sees the diff and approves or denies each change. There is no standing permission for a write. The way is that of the automation changes (TASK-290). The user asked for it on 2026-12-31.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent with the right to read lists and reads config files. The right is off by default. Without it, no call reaches HA (test)
- [ ] #2 secrets.yaml, .storage, databases, logs, custom_components, backups and each path outside the config folder (also through .. or a symlink) are never readable or writable. The app and the integration each check this (tests)
- [ ] #3 Each write needs the approval of a person for exactly the content that the card showed. No setting, right or earlier approval can replace it, and an agent cannot approve (tests)
- [ ] #4 The card shows the diff of each file, readable on a phone, with the reason of the agent and a warning when a line looks like a secret
- [ ] #5 When a file changed after the proposal, the approval writes nothing and says so
- [ ] #6 HA checks the configuration. A change that makes it invalid does not stay on disk, and the agent and the person read the error
- [ ] #7 A change of several files is written completely or not at all, also when HA or the app stops in the middle
- [ ] #8 The write itself reloads and restarts nothing. The person can start the matching reload from the card, and a restart of HA needs its own confirmation
- [ ] #9 A person can undo an approved change while the files are as the change left them
- [ ] #10 An older integration or a missing link gives a clear message, and the default agent knows how to propose a change
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Plan approved on 2026-12-31. Right tools.config_files (off by default, not part of admin) for reads and proposals. A second switch in the HA integration, off by default. Whole files in a proposal. The integration validates a staged copy with the functions of HA, then writes with a journal, validates again and puts the old files back on a new problem. A bad file must never reach the live folder, because HA in recovery mode loads no custom integration. automations.yaml is read only (TASK-290 has its routes). Folders of other programs are closed. Known gap: a power cut between two renames of one change.
<!-- SECTION:PLAN:END -->
