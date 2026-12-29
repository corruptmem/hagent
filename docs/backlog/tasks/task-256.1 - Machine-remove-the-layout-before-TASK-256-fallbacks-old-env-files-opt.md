---
id: TASK-256.1
title: 'Machine: remove the layout before TASK-256 (fallbacks, old env files, opt/)'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-19 02:15'
updated_date: '2026-12-29 14:38'
labels: []
dependencies:
  - TASK-256
parent_task_id: TASK-256
priority: low
ordinal: 388000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-256 moved each machine to one /hagent folder (ipc/, bin/, run/). To keep the machines of the old layout working, it kept transitional code: socket and metadata fallbacks in the machine-agent package, two extra env files from deploy/machine/update-agent.sh, an image gate in the app, and the host folder opt/. When no machine has the old layout and no agent shows the problem image_outdated, this code is dead. Remove it, so that the old layout cannot come back by a mistake.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 hagent_machine/channel.py and hagent_runner/channel.py use only /hagent/ipc/hagent.sock; OLD_SOCKET and its fallback are gone
- [x] #2 hagent_agent/settings.py reads only /hagent/run; OLD_METADATA and metadata_dir fallback are gone
- [x] #3 update-agent-inside.sh no longer writes 05-hagent-env-old-layout.conf or hagent-old-layout.sh; the tidy phase stays only as long as a machine can still hold them, or the README says how to remove them by hand
- [x] #4 The app no longer has the image gate for the move: Machines.old_image, _may_move, write_old_env, old_opt_dir, READABLE_FILES/read_small_file (if no other user), and the problem image_outdated of a machine; the availability check for the image property stays
- [x] #5 The allowlist no longer accepts hagent-opt or hagent-meta in a removal (OLD_LAYOUT_DEVICES, old_layout_device), and relayout and _old_layout go
- [ ] #6 deploy/machine/README.md section 9 and design-machine.md section 3.2 no longer describe the old layout as current; the host folder /var/lib/hagent-machines/opt is gone on the VM (operator step in the notes)
- [x] #7 Tests of the old layout are removed or changed to prove that the old devices and raw.lxc are refused
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: AC 1 to 3 cover code that TASK-261 removes from this repository. Do them there, or drop them when TASK-261 is done.

2026-12-25 backlog review at 6339f742. To Do is correct: no work started. No live machine has the old layout, so the task can start. The host folder opt/ is still on the VM.

2026-12-29: landed in e8dabb6b, not deployed. The full check passed on the merge e8dabb6b: 5921 app tests, 458 and 316 integration tests, web and hagent-cli. Not deployed. Criteria 1 to 3: TASK-261 removed this code; a search confirms that nothing remains. The app refuses only the old mounts (hagent-opt, hagent-meta, run/hagent) at a start, a reconnect and a revert. Any other edit by hand gives one warning. Criterion 6 is open: the documents are done, the host folder opt/ is still on the VM. Before the deployment: 43 saved versions on the VM (28 and 15) have the old layout and cannot be restored after it; both live machines have the present form. The real Incus tests do not boot on the build server, also not on main, so they need a run on another host.

2026-12-29: live since 14:32 UTC (app 6183fc3c on the VM) and 14:35 UTC (integration, link revision 23).
<!-- SECTION:NOTES:END -->
