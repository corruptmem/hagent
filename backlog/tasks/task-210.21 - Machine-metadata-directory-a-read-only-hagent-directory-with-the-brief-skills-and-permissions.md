---
id: TASK-210.21
title: >-
  Machine metadata directory: a read-only /hagent directory with the brief,
  skills and permissions
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-10 11:51'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
priority: high
ordinal: 302000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-10 that the app gives a machine agent all of its metadata as files, and the agent decides what to do with them. The app mounts a read-only directory /hagent in the machine. It holds brief.md, skills/ (one directory for each attached skill), permissions.json (HA scope, peer agents, egress hosts), subscriptions.json, outputs.json, budget.json and a default AGENTS.md. The default AGENTS.md only points at the directory. The app refreshes the files when the definition changes. Update docs/design-machine.md first (section 3.2 and a new section), then build it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 docs/design-machine.md describes the directory, each file and its format, and when the app refreshes it
- [ ] #2 The machine sees /hagent read-only; a write from the machine fails (test)
- [x] #3 A change of the brief, skills or scope in the definition shows in /hagent without a restart of the agent, within the refresh bound that the spec gives (test)
- [x] #4 The default AGENTS.md of a new machine agent points at /hagent and says nothing else that the files already say
- [ ] #5 The default agent of the image reads its brief and skills from /hagent (manual check on the VM, recorded in the notes)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Update docs/design-machine.md first: section 3.2 (device and path), a new section 3.6 (each file, its format, the refresh bounds), sections 5.9 and 6.
2. Add the disk device hagent-meta: source <root_dir>/meta/<machine>, path /hagent, read-only. Add an exact check to the allowlist. A create needs the device. A machine that exists gets it at its next converge. A revert sets it again. A delete removes the host folder.
3. Add machine/metadata.py: collect the files from the definition, the skill store, the trigger table and the output tables with an explicit list of fields. Write one complete set into a new folder and swap one symlink. Cap the size of the skills.
4. Write the set before the machine starts and before the definition_changed wake. A sweep each 60 s covers sources outside the definition.
5. Show the definition field skills for machine agents, with a probe.
6. Tests on the fake Incus and one test on a real Incus socket that skips without one.
7. CHANGELOG fragment, deploy README, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built the metadata directory /hagent.
- The outer shell adds the read-only disk device hagent-meta to each machine. The source is <root_dir>/meta/<machine>. The allowlist refuses each other source, path or mode. A machine of an earlier app version gets the device at the app start, with no restart. A revert sets it again.
- machine/metadata.py writes AGENTS.md, brief.md, skills/, skills.json, permissions.json, subscriptions.json, outputs.json and budget.json. It writes a full set into a new folder and swaps one symlink.
- The app writes the files before the definition_changed wake and before each start. A check each 60 s covers skills, triggers, outputs, peer names and the default budget.
- The attached skills are the definition field skills (the skill store of the app). The definition view of a machine agent now shows this field.
- Limits: 8 MiB for all skills of one agent, 1 MiB for each JSON file.
- Open: no Incus socket exists on the build host. The write test for AC 2 (test_machine_incus.py, test_the_metadata_directory_is_read_only_and_updates_in_place) skipped. Run it on the VM.
- Open: AC 5. The default agent does not read /hagent yet. TASK-210.19 changes the agent and the image.

Second step: the app keeps at most two old sets of files. The check of each minute skips an agent whose lock is held, so one long Incus operation does not delay the other agents. AC 2 stays open until the real Incus test passes on the VM. The tests of AC 3 and AC 4 pass (test_machine_metadata.py, test_machine_requests.py).
<!-- SECTION:NOTES:END -->
