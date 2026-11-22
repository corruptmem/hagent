---
id: TASK-34
title: 'Spike: network-isolated sandbox runtime inside the app container'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 03:28'
updated_date: '2026-11-22 04:08'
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
- [x] #1 spikes/task-34/ holds a runnable probe and a result file; the probe runs locally in Docker with the same seccomp, AppArmor and capability settings that the Supervisor applies to an app (documented with sources)
- [x] #2 The result names the runtime, the exact privileges it needs in config.yaml, and the security rating change, with sources
- [x] #3 The probe shows that code in the sandbox has no network interface except loopback, cannot reach the HA or Supervisor addresses, cannot read /data, the environment of the app, or another workspace, and cannot gain privileges
- [x] #4 The probe shows working limits for CPU time, memory, process count, file size and wall time, and that a fork bomb or memory hog does not affect the app process
- [x] #5 The result gives the image size increase for a sandbox root file system with bash, Python, pandas, numpy and scipy, and the start-up time of one sandbox run
- [x] #6 The result lists what must be checked on a live HA OS install (for example kernel features, AppArmor) and docs/design.md records the decision
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the Supervisor source (docker/interface.py, docker/app.py, apps/model.py, apps/utils.py) and the Docker defaults (moby AppArmor template, masked paths). Record the app container settings with file paths and commits.
2. Run bwrap in a local container with those settings. Find each blocker (AppArmor deny mount, masked /proc).
3. Write an app AppArmor profile (docker-default plus a bwrap child profile that may create user namespaces and mount).
4. Write a sandbox launcher (setpriv to a per-workspace UID, rlimits, oom_score_adj, bwrap with all namespaces, separate read-only rootfs, workspace bind, no /proc, harness seccomp filter).
5. Write a probe that runs inside a container built from the HA base image with the Supervisor settings. It checks network, Supervisor reachability, /data, environment, other workspace, privileges, limits, fork bomb and memory hog, with positive controls and an app heartbeat. It also runs the harness BubblewrapWorkspace once.
6. Measure the rootfs size and start-up time.
7. Write spikes/task-34/README.md and result.json, and a sandbox section in docs/design.md.
8. Merge impl2, run mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Reference (lead, 2026-11-22): prefer what the framework already has. pydantic-ai-harness 0.68 (pinned in app/pyproject.toml) ships BubblewrapSandbox / BubblewrapWorkspace (bwrap + seccomp socket filter, no network), a Shell capability, a FileSystem capability, and core pydantic_ai.workspaces (Workspace, LocalWorkspace). Evaluate BubblewrapSandbox(LocalWorkspace(...)) first. Its README says it is NOT a boundary by default: it mounts the host files read-only, shares the PID namespace and needs user namespaces. Check which bwrap_args (for example --unshare-pid, --tmpfs /data, --clearenv, a separate read-only root) and which Supervisor settings make it a real boundary inside the app container. Pyodide/WASM is ruled out (retired by its maintainers in 2026, sandbox-escape CVEs).

Result: spikes/task-34/README.md and result.json (run.sh, Linux 7.0, Docker 29.1.3).
- Supervisor defaults (supervisor fe91b8db): seccomp=unconfined for every container (docker/interface.py:203-207); no apparmor.txt means Docker docker-default, which has deny mount (moby 8b0c45e4 profiles template.go:74); default capabilities; oom_score_adj 200. Rating rules in apps/utils.py:26-97: hagent is 7 now.
- Blockers found: docker-default deny mount; Docker masked /proc paths stop a new procfs in a user namespace with a PID namespace (confirmed with systempaths=unconfined); read-only /proc/sys stops bwrap --disable-userns; AppArmor refuses the profile change under no_new_privs.
- Decision: bwrap through a hagent launcher (choom, setpriv to one UID per workspace, prlimit, bwrap with all namespaces, separate read-only rootfs, no /proc, harness seccomp filter plus a prefix that blocks new user namespaces). config.yaml unchanged; ship apparmor.txt (docker-default plus a bwrap child profile). Rating 7 to 8.
- Harness BubblewrapWorkspace unchanged fails here and is not a boundary (ro-bind of /, shared PID namespace, root user, no limits).
- Probe evidence: only lo; Supervisor and HA unreachable (app controls reach both); /data, s6 env file, other workspace absent; 7 fixed env vars; UID 1000 in, workspace UID out, no capabilities, no_new_privs, seccomp mode 2; kill of app PID gives ESRCH; nested userns blocked. Limits: CPU, address space, nproc (fork bomb capped at 64), file size, /tmp size, wall time; app heartbeat gap at most 13.4 ms; OOM variant (1 GiB container, test only) killed 6 of 8 sandbox processes and not the app. Renamed profile local_hagent works.
- Size: rootfs 353 MiB, 108 MiB gzip. Start-up: 8.2 ms median for true, 448 ms with pandas, numpy and scipy imports.
- Live checks for the lead are listed in the README (userns in the HA OS kernel, parser support for abi 4.0 and userns rule, restrict sysctl, labels on HA OS, Docker masks, feature flags).
- docs/design.md: section 19.1 and a row in section 22.
- Checks: mise run check passed after git merge impl2 (1532 app tests, integration 43+10, frontend 200).

Lead review: merged into impl2. Live read-only checks on the HA OS host (2026-11-22, through the SSH app): kernel 6.18.37-haos, CONFIG_USER_NS=y, /proc/sys/user/max_user_namespaces = 22871 (live check 1 passes), /proc/sys/kernel/apparmor_restrict_unprivileged_userns does not exist (live check 3 passes). AppArmor features are not visible from the SSH app (securityfs not mounted), so live checks 2, 4, 5, 6 and 7 stay open until a build with the profile runs on the live HA.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Spike done. bwrap through a small hagent launcher gives a real boundary inside the app container with no new Supervisor privileges: config.yaml stays as it is, and the app ships an apparmor.txt (docker-default plus a bwrap child profile), which raises the security rating from 7 to 8. Evidence: spikes/task-34/run.sh ran the probe in five containers with the Supervisor settings (sources cited in the README); result.json shows network, data, environment, workspace and privilege isolation with positive controls, working limits, an app that survives a fork bomb and an OOM, a 353 MiB rootfs (108 MiB gzip) and 8 ms / 448 ms start-up. The facts that need a live HA OS install are listed in the README for the lead. docs/design.md section 19.1 records the decision. mise run check passed.
<!-- SECTION:FINAL_SUMMARY:END -->
