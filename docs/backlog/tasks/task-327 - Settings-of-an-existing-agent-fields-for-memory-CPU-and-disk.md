---
id: TASK-327
title: 'Settings of an existing agent: fields for memory, CPU and disk'
status: Done
assignee: []
created_date: '2027-01-02 03:38'
updated_date: '2027-01-02 04:09'
labels:
  - frontend
dependencies: []
priority: medium
ordinal: 589000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person can set the limits of a machine only when they create an agent. Afterwards, no screen can change them: only the API or an approved request of the agent can. Add fields for memory, CPUs and disk to the Settings panel of an existing agent. The live limit can differ from the saved one, because a person can set a limit directly in Incus and hagent keeps it. The fields must show what the machine really has.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The Settings panel of an existing agent shows the memory (MiB), CPUs and disk (GiB) that the machine has now, and a person can change each one
- [x] #2 When the live limit and the saved one differ, the panel says so, and a save of another field changes neither of them
- [x] #3 A person can save the live value as the saved one: memory 1228 in Incus and 2048 in the definition becomes 1228 in both
- [x] #4 A value out of the range or above the machine settings gives a clear message at its field, and nothing changes
- [x] #5 The panel warns before a lower memory limit that the use now can pass, because the kernel then stops programs
- [x] #6 The fields work with a phone width and match the other fields of the panel
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The Settings panel of an existing agent has fields for memory, CPUs and disk. Each field shows the limit in Incus and says when the saved value differs. One button saves the live value. A save changes only its own limit. New route GET api/agents/{id}/machine/limits. Proved on the playground with a real machine: a limit set by hand stays when another field changes. An outside review found 5 faults, all fixed. Landed as 31092922. Not on the live server yet.
<!-- SECTION:FINAL_SUMMARY:END -->
