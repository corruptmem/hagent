---
id: TASK-259
title: 'Machine channel folder: root in the machine can remount it writable'
status: Done
assignee: []
created_date: '2026-12-19 03:03'
updated_date: '2026-12-31 06:39'
labels:
  - machine
  - security
dependencies: []
priority: high
type: bug
ordinal: 389000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found on 2026-12-19 by the Incus test test_the_three_mounts_below_hagent_are_read_only (TASK-256) on the VM. The channel folder (/hagent/ipc, before TASK-256 /run/hagent) is a raw.lxc bind with the options bind,ro. LXC does not lock this read-only flag. Root in the machine runs "mount -o remount,rw,bind /hagent/ipc" with success. Then it can delete or replace its socket and write files into the host folder channels/<machine>/, which is on the host disk outside the disk limit of the machine. The Incus disk devices (/hagent/bin, /hagent/run, before them /opt/hagent and /hagent) refuse the same remount (exit 32). The same raw.lxc entry was in production before TASK-256, so the fault is older than TASK-256.

Two candidate fixes, to prove with the probe on the VM:
A. The host folder channels/<machine>/ belongs to host root with mode 0711, and the socket belongs to the mapped root of the machine with mode 0600. A writable remount then gives no write access: the machine has no capability over an inode of an unmapped owner. Non-root processes in the machine use the TCP channel.
B. Replace the raw.lxc bind with a read-only Incus disk device, as for /hagent/bin and /hagent/run. Check first why decision D1 chose raw.lxc.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Root in the machine cannot write into the host channel folder by any remount, and cannot delete or replace the socket; the Incus test proves it
- [x] #2 A host user other than root still cannot connect to the socket (test)
- [x] #3 The app, the default agent and the runner still reach the channel on the socket and on TCP
- [x] #4 A machine that runs gets the fix at its next start, and design-machine.md section 3.1 states the new rule
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23, sandbox test on Incus: confirmed. Root in a machine can remount /hagent/ipc writable and write to the host root disk outside its disk limit. Production has this fault already. Not tested: whether a symlink planted there can redirect the root-side proxy or the app.

2026-12-25 backlog review at 6339f742. In Progress, because the sandbox test of 2026-12-23 proved the fault. The fix has not started: allowlist.py still writes the bind with ro.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The three folders below /hagent are locked read-only disk devices, and root of the host owns their folders. A machine gets this at its next start, and the page of its agent asks for the restart. Proof on a real Incus: 61 of 62 tests pass and 1 is skipped (the kernel lacks its ABI). The default agent of main ran as a machine of the app with a direct connection to the socket. Three reviews. Landed as 12a8505f. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
