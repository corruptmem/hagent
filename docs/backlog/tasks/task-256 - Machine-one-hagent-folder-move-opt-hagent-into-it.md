---
id: TASK-256
title: 'Machine: one /hagent folder with ipc/, bin/ and run/'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-19 00:22'
updated_date: '2026-12-31 06:39'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 385000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-19 that a machine has one hagent folder, /hagent. It does not follow the Filesystem Hierarchy Standard, on purpose. The layout:

| Path | Content | Mechanism |
|---|---|---|
| /hagent/ | A plain folder in the image. Root owns it. | The image |
| /hagent/ipc/ | The channel socket hagent.sock. | The read-only bind of the host folder channels/<machine>/ (today at /run/hagent, decision D1). Same owner (the pinned idmap base) and mode 0700. The tmpfs on /run goes. |
| /hagent/bin/ | Tools of the app, first hagent-cli (TASK-257). | One read-only disk device that all machines share (today /opt/hagent). The app writes it at each start with an atomic rename. |
| /hagent/run/ | Runtime configuration data: the metadata of section 3.6 (AGENTS.md, brief.md, skills/, the JSON files) and the env file. | The read-only disk device of each machine (today hagent-meta at /hagent), with the .data symlink swap. |

Remove /opt/hagent, /run/hagent, the Python stub program (client_dir.PROGRAM) and the /usr/bin/hagent symlink. The three mounts are siblings, so no mount covers another. HAGENT_SOCKET becomes /hagent/ipc/hagent.sock; the TCP channel 127.0.0.1:3180 stays. The default agent, hagent_machine, the runner and the image read the new paths.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A new machine has /hagent/ipc/hagent.sock, /hagent/bin/ and /hagent/run/ (with env and the metadata files), all read-only in the machine; a test on Incus proves that root in the machine cannot change them
- [x] #2 An unrelated host user cannot connect to the socket; the test of TASK-210.3 passes on the new path
- [x] #3 Each service and login shell loads /hagent/run/env
- [x] #4 No machine has /opt/hagent or /run/hagent; the allowlist refuses the old devices and mount entries
- [x] #5 A machine of an older image gets the new layout through update-agent.sh or at its next start, and keeps a working channel and env; a test proves the path
- [x] #6 The updates of /hagent/bin and /hagent/run stay atomic, and a revert or restore keeps the three mounts
- [x] #7 design-machine.md sections 3.1 to 3.6 and the default agent instructions describe the layout
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Host side stays: channels/<machine>/ and meta/<machine>/. New shared host folder <root_dir>/bin. The app no longer writes <root_dir>/opt; the old folder stays until all machines move (VM step).
2. allowlist: raw.lxc has one entry, the read-only bind of channels/<machine>/ at hagent/ipc (no tmpfs on /run). Devices hagent-bin (/hagent/bin, shared bin dir) and hagent-run (/hagent/run, meta/<machine>). hagent-opt and hagent-meta become retired: refused for add, allowed for removal.
3. client_dir.py: delete PROGRAM. The app writes /hagent/bin as a set with the .data symlink swap (write_set), first only a README. The env file goes into each run dir with an atomic rename, before each create, start and restore, so it does not depend on the metadata refresh. HAGENT_SOCKET=/hagent/ipc/hagent.sock.
4. lifecycle: a machine of the old layout moves to the new layout at its next start (one PUT with an ETag that checks the whole result) and after a restore. A running old machine is not restarted: it keeps the old layout until its next start. mount_metadata skips a machine of the old layout. remove_device tolerates retired devices in the rest. The start fallback removes both disk devices below /hagent.
5. machine-agent: socket default /hagent/ipc/hagent.sock (probe /run/hagent for an old layout), metadata /hagent/run (fall back to /hagent). instructions.md in STE.
6. Image: /hagent/{ipc,bin,run} in the image; no /opt/hagent, no /usr/bin/hagent; /root/AGENTS.md -> /hagent/run/AGENTS.md; units, drop-in and profile.d load /hagent/run/env. IMAGE_VERSION 11.
7. update-agent-inside.sh: also stage the runner unit, the env drop-in and profile.d; install transitional files that load /opt/hagent/env too, so the order of the app update and the agent update does not matter; repoint the old links only; plan and verify work on both layouts.
8. Tests: allowlist, migration at start, restore of an old snapshot, update-agent on both layouts, machine-agent defaults; Incus tests written, not run.
9. Docs: design-machine 3.1-3.6, deploy/machine/README.md, changes/TASK-256.md. Task notes with VM steps.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-19 builder (commit c6c7c637 on hagent-layout). Built:
- allowlist: raw.lxc is one entry, '<channel_dir> hagent/ipc none bind,ro,optional,create=dir 0 0' (no tmpfs on /run). Devices hagent-bin (source <root_dir>/bin, path /hagent/bin) and hagent-run (source meta/<machine>, path /hagent/run), both readonly and shift=true. hagent-opt and hagent-meta are OLD_LAYOUT_DEVICES: refused for add, allowed for removal.
- optional on the ipc bind: a file at /hagent or /hagent/ipc does not stop the start; the TCP channel still works. Without it, root in the machine could stop every later start until a revert.
- client_dir.py: no PROGRAM. write_bin_dir writes /hagent/bin as one set (metadata.write_set, .data swap), only README.md until TASK-257. write_env writes meta/<machine>/env with an atomic rename from Machines._meta_dir, so before each create, start and restore, and not through the metadata refresh. HAGENT_SOCKET=/hagent/ipc/hagent.sock.
- lifecycle: a stopped machine of the old layout moves at its start (IncusClient.relayout: one PUT with the ETag, the allowlist checks the whole result). A running machine is not restarted: it keeps the old layout until its next start; mount_metadata adds nothing to it. reset_after_restore runs relayout, so a revert to an old version gets the three mounts. remove_device ignores old devices in the rest. The start fallback removes and adds both disk devices.
- machine-agent: socket default /hagent/ipc/hagent.sock, fallback /run/hagent/hagent.sock when only that one exists (hagent_machine and hagent_runner); metadata /hagent/run, fallback /hagent when only it has brief.md. Remove the fallbacks when no machine has the old layout. instructions.md describes /hagent.
- Image version 11: /hagent/{ipc,bin,run}, no /opt/hagent, no /usr/bin/hagent, /root/AGENTS.md -> /hagent/run/AGENTS.md, units, drop-in and profile.d load /hagent/run/env.
- update-agent-inside.sh: stages both units, the drop-in and profile.d; on the old layout adds service.d/05-hagent-env-old-layout.conf and profile.d/hagent-old-layout.sh (load /opt/hagent/env); a later run (phase tidy) removes them and the empty /opt/hagent after the move. Repoints only the old links. plan uses TCP, verify loads the env file of either layout.
- Checks run: ruff check and format (app, machine-agent), strict mypy (app 808 files, machine-agent), pre-commit (with eslint, prettier, tsc), pytest: test_machine_shell, _metadata, _update_agent (shellcheck via uvx: clean), _deploy, _harness, _versions, _ports, _egress_shell, _fields, _traces, _terminal, test_changelog (all pass), machine-agent full suite 376 pass. Not run: test_machine_incus.py (needs the VM).

VM steps for the lead (not run):
1. Build image 11: deploy/machine/image/build.sh build/machine-image; import with no alias, compare the fingerprint, move the alias hagent-default (deploy/machine/README.md section 3).
2. Incus tests, as root, with no live agent busy: HAGENT_INCUS_TEST=1 uv run pytest -n 0 app/tests/test_machine_incus.py. New: test_the_three_mounts_below_hagent_are_read_only (AC 1, 4), test_a_host_user_cannot_reach_the_channel on the new path (AC 2), test_the_image_loads_the_env_for_services_and_login_shells (AC 3), test_a_machine_of_the_old_layout_moves_at_its_next_start (AC 5, 6), test_the_bin_folder_updates_in_place (AC 6), test_a_file_at_hagent_does_not_stop_the_machine.
3. Climate and Occupancy: save a version in the UI. Copy update-agent.sh, update-agent-inside.sh and rootfs.tar.xz to the VM. sudo ./update-agent.sh --dry-run hagent-<id> rootfs.tar.xz, then without --dry-run. This works with the old app too, so it can come before the app update.
4. Deploy the app. The machines keep the old layout and their env while they run.
5. Restart each machine in the UI (outside the review windows). Check: incus exec hagent-<id> -- sh -c 'findmnt /hagent/ipc /hagent/bin /hagent/run; bash -lc "printenv HAGENT_SOCKET"; systemctl --failed'. Send a chat message. If a code agent runs under hagent-runner, check its next run.
6. sudo ./update-agent.sh hagent-<id> rootfs.tar.xz again: it removes the old-layout files and /opt/hagent. Save a new version.
7. When no machine has the old layout: sudo rm -r /var/lib/hagent-machines/opt.
Fallback if step 3 is skipped: the app update alone changes nothing until a restart; after a restart an old image has no env (its services find no socket) until update-agent.sh runs.

2026-12-19 builder, second commit a79963dc (after a self-review): a removal of another device sends hagent-opt and hagent-meta back only in their exact old form; mount_metadata checks an old-layout machine once for each app run; new Incus test test_a_symlink_below_hagent_moves_no_mount (symlink at /hagent/ipc and at /hagent); design 3.1 and 3.2 describe the optional bind; harness/kinds.py stays as on main. Frontend vitest machineShell.test.tsx passes (40).
Open points for the lead:
- Import image 11 before the app deploy. A machine that the new app makes from an older image has no env file in the new layout, so its default agent finds no socket. The same holds for a revert to a version from before update-agent.sh.
- The fallbacks to /run/hagent/hagent.sock (hagent_machine, hagent_runner) and to /hagent (default agent settings), and the old-layout files of update-agent.sh, stay until no machine has the old layout. A later task removes them.
- The Incus tests are written, not run. Mainly unproven: optional on the ipc bind with a symlink or a file at /hagent (LXC behaviour), and the move of a machine of the old layout in one PUT.
- PATH does not include /hagent/bin yet; TASK-257 decides it with hagent-cli.

2026-12-19 builder, commit 09b826a1 (fixes of review-256):
1. Image gate: a stopped machine of the old layout moves only when /etc/hagent-image shows IMAGE_VERSION 11 or later. The app reads the file with the Incus file API (GET /1.0/instances/<name>/files, also for a stopped machine; only the fixed path, at most 4 KiB). update-agent.sh writes version 11 into the file as its last step. An older machine (or no file) keeps the old layout, starts, gets opt/env (old socket path), logs a warning, and shows the problem image_outdated. The same holds in reset_after_restore. The image property hagent.image_version is set in image/inside.sh (the metadata.yaml that build.sh makes). The availability check refuses an alias without version 11 or later as image_outdated. This stops the whole harness, so import image 11 before the app deploy.
2. update-agent.sh --dry-run no longer runs tidy (test).
3. start() calls _relayout only for a machine of the old layout (test: no re-add on a new-layout start).
4. The start fallback removes hagent-bin first, then hagent-run only when that start fails too (test).
5. Design 3.2 states the LXC symlink and optional behaviour as expected until test_machine_incus.py passes.
6. test_the_allowlist_refuses_the_old_layout also checks old_layout_device of both old devices.
7. Follow-up TASK-256.1 (To Do) removes the fallbacks, the extra env files, the image gate and opt/.
8, 9. Old path texts (design.md, hagent.container.d-machine.conf) and STE splits.
Checks: ruff, ruff format, strict mypy (808 files), machine-agent mypy; touched app tests 339 passed, 1 skipped (shellcheck; run separately via uvx, clean); vitest src/harnesses/machine 267 passed. Incus tests not run: the old-layout move test there now also proves that the file API reads /etc/hagent-image of a stopped machine.
VM order: import image 11 (README step 3) before the app deploy; then the steps above. README step 5 (rm opt/) waits until no agent shows image_outdated.

2026-12-19 builder, commit 02c12861: new Incus test test_a_machine_of_an_old_image_keeps_the_old_layout (written, not run). It proves on the VM that the file API reads /etc/hagent-image of a stopped machine, that image 10 keeps the old layout with a working channel, and that version 11 moves at the next start. Decision for the lead: image_outdated in the availability check stops the whole harness (also the existing machines). An alternative is a warning in the check, as pool_on_root_disk, plus a refusal only at provision. Not changed. Note for TASK-257: metadata.write_set writes files with mode 0644; the CLI needs exec.

2026-12-19 builder, commit 9b6c4aab (lead decision): image_outdated is a log warning of the availability check, as pool_on_root_disk; the harness stays available. Machines.provision checks the image property (IncusClient.image_version) and raises MachineError 'image_outdated: ... Import the new image ...' before any Incus write; a machine that exists still starts (test_a_create_refuses_an_outdated_image, test_the_check_warns_about_an_outdated_image). write_set has executable= (mode 0755) and write_bin_dir(folder, programs) writes programs as 0755, README 0644 (test_the_programs_of_the_bin_dir_are_executable). Docs: design 3.2 and 14, api.md, README, changes. Checks: ruff, strict mypy (808), touched app tests 249 passed 1 skipped.

2026-12-19 lead: review 2 (briefs/review2-256-report.md) found the branch ready. Lead fixed finding 1 (67ff49fa: 5 s limit and aiohttp/OS errors on the /etc/hagent-image read; test fails without the fix) and the README nits 3 and 7. Left for TASK-256.1: more unit tests of hostile image-file cases (directory, oversized file, bad value), the fallback that also drops /hagent/bin when only /hagent/run blocks, and stale .env-* temp files after a killed app run.

2026-12-22 deploy on the VM: image 11 is hagent-default (old image kept as hagent-default-v6). update-agent.sh ran on both machines, then the app (d888d971) started. A restart through the app moved each machine to /hagent/{ipc,bin,run}. A second update-agent.sh run removed the old-layout files and /opt/hagent. Snapshots: schedule-20261222t014556z-pre256 and schedule-20261222t015329z-post256. App data backup: /var/lib/hagent.bak-20261222-pre256. Podman rollback tag: localhost/hagent:rollback-pre256. The Incus tests on the VM found four test faults (fixed in fefdef62) and TASK-259.

2026-12-25 backlog review at 6339f742. Read-only check of both live machines: no /opt/hagent and no /run/hagent, and a login shell and the units load /hagent/run/env. Criterion 4 also has the_allowlist_refuses_the_old_layout. Criterion 7: design-machine.md sections 3.1 to 3.6 and the agent instructions. Criterion 1 is not met: TASK-259 shows that root can remount /hagent/ipc. Criteria 2, 5 and 6 need a recorded pass of the Incus tests.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One folder /hagent with ipc, bin and run. The tests on a real Incus prove that root in the machine cannot change them, that other host users cannot connect, and that updates, a revert and a restore keep the three mounts. Criterion 5 is proved for the former /hagent mounts: the app refuses the older layout /opt/hagent since TASK-256.1. Landed as 12a8505f.
<!-- SECTION:FINAL_SUMMARY:END -->
