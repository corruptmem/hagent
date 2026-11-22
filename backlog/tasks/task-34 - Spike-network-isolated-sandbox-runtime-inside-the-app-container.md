---
id: TASK-34
title: 'Spike: network-isolated sandbox runtime inside the app container'
status: To Do
assignee: []
created_date: '2026-11-22 03:28'
updated_date: '2026-11-22 03:30'
labels:
  - spike
dependencies: []
priority: high
ordinal: 37000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Agents need a place to run their own analysis code (bash and Python with pandas, numpy and scipy) on data that the existing tools write as files. The code must run in a light container with no network at all, and must not see the app token, the database, the link secret, the options file or other agents' files.

The app runs as an HA app (Docker, Debian base, amd64) under the Supervisor. It cannot start Docker containers (docker_api is out: it gives root on the host). This spike finds the lightest runtime that gives a real container boundary inside the app container, for example bubblewrap or nsjail with new mount, PID, IPC, UTS and network namespaces, a read-only root file system with Python and bash, and a writable workspace bind mount. It finds the minimum Supervisor privileges that the runtime needs (for example a capability in config.yaml, an AppArmor profile, or none if user namespaces work under the default seccomp profile), and the effect of each on the app security rating. It also finds how to limit CPU time, memory, processes, file size and wall time (cgroup v2 delegation or rlimits).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 spikes/task-34/ holds a runnable probe and a result file; the probe runs locally in Docker with the same seccomp, AppArmor and capability settings that the Supervisor applies to an app (documented with sources)
- [ ] #2 The result names the runtime, the exact privileges it needs in config.yaml, and the security rating change, with sources
- [ ] #3 The probe shows that code in the sandbox has no network interface except loopback, cannot reach the HA or Supervisor addresses, cannot read /data, the environment of the app, or another workspace, and cannot gain privileges
- [ ] #4 The probe shows working limits for CPU time, memory, process count, file size and wall time, and that a fork bomb or memory hog does not affect the app process
- [ ] #5 The result gives the image size increase for a sandbox root file system with bash, Python, pandas, numpy and scipy, and the start-up time of one sandbox run
- [ ] #6 The result lists what must be checked on a live HA OS install (for example kernel features, AppArmor) and docs/design.md records the decision
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead, 2026-11-22): prefer what the framework already has. pydantic-ai-harness 0.68 (pinned in app/pyproject.toml) ships BubblewrapSandbox / BubblewrapWorkspace (bwrap + seccomp socket filter, no network), a Shell capability, a FileSystem capability, and core pydantic_ai.workspaces (Workspace, LocalWorkspace). Evaluate BubblewrapSandbox(LocalWorkspace(...)) first. Its README says it is NOT a boundary by default: it mounts the host files read-only, shares the PID namespace and needs user namespaces. Check which bwrap_args (for example --unshare-pid, --tmpfs /data, --clearenv, a separate read-only root) and which Supervisor settings make it a real boundary inside the app container. Pyodide/WASM is ruled out (retired by its maintainers in 2026, sandbox-escape CVEs).
<!-- SECTION:NOTES:END -->
