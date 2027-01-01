---
id: TASK-325
title: >-
  Status page: what the agent does and the health of its machine, with no
  repeats
status: Done
assignee: []
created_date: '2027-01-01 19:14'
updated_date: '2027-01-01 20:14'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 587000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The status page has one flat table of the busiest processes of the machine. The operator wants to see what the agent itself does in the background. The control group of a process tells it: all that the agent starts from its shell stays in the group of the service of the agent, also after setsid, a double fork and in tmux. Services have groups of their own. Nothing about the way in which commands start changes, and no harness feature is added.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The status page shows first what runs under the agent: each command with its title, its age, CPU and memory, with its child processes together; the processes of the agent itself stand apart
- [x] #2 A detached process (setsid, double fork, tmux) that the agent started still shows under the agent
- [x] #3 The services that are not part of the image show as a second group, and the system is folded
- [x] #4 A person can open an entry to see its command and its processes, and can stop it after a confirmation
- [x] #5 The chat shows a small note with the number of commands that still run while no turn runs; it opens the status page
- [x] #6 An agent with its own program and an older image still show a correct list
- [x] #7 The page has five parts in this order: head with the on/off switch and problems, under the agent, its services with their ports, the machine, and a closed fold with details
- [x] #8 The definition no longer shows there, and no field or control of the old page is lost: a table in the report names the new place of each one
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Status shows in this order: the state with the switch and the problems, what runs under the agent, its services with ports, the machine and a closed fold. A person can stop a command; the app checks its identity again and writes the audit log. The definition moved to one fold in History. One fixed program in the machine gives the list: 0.6 s with 400 processes, before 18 s. Reviewed by a second model, 11 findings fixed. Landed as e12580d0 and 82ff9f93 (title of a command below the script of the shell tool). Checked in a real isolated Incus and on the playground. An agent with an older image shows its agent program in the list of services. Not checked: a screen reader. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
