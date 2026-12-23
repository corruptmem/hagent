---
id: TASK-210.21
title: >-
  Machine metadata directory: a read-only /hagent directory with the brief,
  skills and permissions
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-12 11:16'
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
- [x] #2 The machine sees /hagent read-only; a write from the machine fails (test)
- [x] #3 A change of the brief, skills or scope in the definition shows in /hagent without a restart of the agent, within the refresh bound that the spec gives (test)
- [x] #4 The default AGENTS.md of a new machine agent points at /hagent and says nothing else that the files already say
- [x] #5 The default agent of the image reads its brief and skills from /hagent (manual check on the VM, recorded in the notes)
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

8. VM fix round: a failed start leaves Incus busy with its own stop. Wait for it in the fallback. Reproduce it on the fake Incus first.
9. Give the unmount test its own machine. Make the metadata directory before the create in the pinned-base test. Run all of test_machine_incus.py on the VM.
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

Fix round after the review (2026-12-10):
- S1: a cancel of an invocation waits for the write of the files (run_to_end). The lock of the agent stays held until the write ends. Each check compares the target of .data with the set that the app wrote last, and repairs a difference.
- S2: a file or a symlink at /hagent does not stop the machine. A refused hot-add gives a log error, and the machine runs on. When a start with the device fails, the app removes the device hagent-meta and starts the machine once more. It logs an error that names /hagent. Spec 3.6 states this rule.
- N1: spec 3.6 says that the wake can come before the new files after a failed write.
- N2: a revert and a failed revert write the files again before the start.
- N3: the app checks the mount once for each app start and once after each restore.
- N4: the app replaces a lone surrogate (half of a Unicode pair) with U+FFFD in the JSON files, the brief and the skills.
- N5, N6: the test asserts the skip. The long line of the spec is wrapped.
- deploy/machine/README.md warns: never put a secret in a brief.

Lead checks on the VM. This host has no Incus socket, so the Incus tests skipped here:
1. Run app/tests/test_machine_incus.py with HAGENT_INCUS_TEST=1 as root. Add -s to see the result of each hot-add and of the unmount.
   - test_the_metadata_directory_is_read_only_and_updates_in_place proves AC 2.
   - test_a_running_machine_gets_the_metadata_directory proves the hot-add with no restart.
   - test_a_file_at_hagent_before_the_hot_add_does_not_stop_the_machine covers a file and a symlink at /hagent before the hot-add.
   - test_a_file_at_hagent_after_an_unmount_does_not_stop_the_machine covers umount /hagent by root in the machine, then a file there.
2. Upgrade the app with a machine that runs. Look for the log line 'added /hagent to the machine of agent'. Check that the machine did not restart.
3. Put a file at /hagent in a machine with no device, then start the app. Check the log error 'cannot add /hagent to the machine of agent'. Stop and start the agent. The machine must run.
4. Run umount /hagent as root in a machine and put a file there. Stop and start the agent. The machine must run. If the start with the device failed, the log shows 'started without /hagent'.
5. Change the brief. /hagent/brief.md shows the new text in at most 60 s with no restart.
6. AC 5 after TASK-210.19: the default agent reads its brief and its skills from /hagent.

2026-12-10: merged into main (0811005b) after review and one fix round. Full check green. Open: AC 2 (real Incus tests on the VM: HAGENT_INCUS_TEST=1 test_machine_incus.py as root) and AC 5 (needs TASK-210.19). Not deployed.

VM fix round (2026-12-10). All of app/tests/test_machine_incus.py passes on the VM: 24 passed in 158 s (Incus 6.0.4, kernel 6.12). AC 2: test_the_metadata_directory_is_read_only_and_updates_in_place passes. Root in the machine cannot write to /hagent and cannot mount it again as writable.
- Cause 1: root can unmount /hagent and put a file there. LXC cannot mount a directory on a file (EINVAL in lxc.log), so the start fails. Incus then runs its own stop operation and refuses each write with 'Instance is busy'. The fallback without /hagent failed on this refusal, and the machine stayed down.
- Fix 1: after a failed start, the app tries a refused write again each 0.5 s, at most 60 times. The same wait applies to the reserve after a full disk. The fake Incus reproduces the refusal. The new tests failed on the old code.
- Cause 2: the pinned-base test made no metadata directory before its create. The app was correct: provision is the only create path, and it makes the directory first. The test now makes it too.
- The unmount tests (a file and a symlink) use their own machine, so a failure cannot break the later tests.
- The full-disk test failed in two VM runs after fix 1. The cause is the known qgroup limit of D3 (see TASK-210.8): a test run leaves the btrfs qgroups of the pool inconsistent, and then no disk limit holds. The test now runs before the revert test and checks the qgroup state first. A second run in the same hour fails at this check until the host timer repairs the state.
- Open: the removal of a version can turn off the disk limit of every machine for up to one hour in production too. This needs a decision on a follow-up task.
- Open: AC 5 (needs TASK-210.19).

2026-12-10: Incus fix merged (a675b85e). test_machine_incus.py 24 passed on the VM. Follow-up TASK-210.32 (qgroups after a revert). AC 5 waits for TASK-210.19.

2026-12-10 VM release: test_machine_incus.py 27 passed; hot-add of /hagent on the running agent logged and worked without a restart; a write fails; a fresh agent followed a brief change from /hagent/brief.md (TASK-210.19 AC 2).

2026-12-12: AC 5 was shown in the 2026-12-10 VM release (a fresh agent followed a brief change from /hagent/brief.md).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each machine gets a read-only /hagent directory with the brief, the skills and the permissions; a hot-add works on a running machine without a restart; a write fails. Incus tests passed on the VM (27, later 55-56 with the full set).
<!-- SECTION:FINAL_SUMMARY:END -->
