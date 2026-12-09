---
id: TASK-209.1
title: 'Standalone install: run the app on a Linux VM with an HA URL and token'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 01:47'
labels:
  - deployment
dependencies: []
documentation:
  - docs/decisions/2026-12-08-run-hagent-on-a-dedicated-vm-next-to-ha.md
parent_task_id: TASK-209
priority: high
type: task
ordinal: 256000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Run the app container image under a service manager on a Debian VM, with HAGENT_HA_URL and a long-lived token of a dedicated HA user, and a data directory on the VM. The integration links by hand (host, port, secret). Document the install for an operator in ASD-STE100. Operator step: create the VM (start size 4 vCPU, 8 GB RAM, 64 GB disk, nested virtualisation on).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app on the VM connects to HA, reconnects after an HA restart, and the integration links to it by hand
- [x] #2 The token never appears in logs, the API or a sandbox; a test covers the log redaction
- [x] #3 An install guide for the standalone install exists (docs), with update and restart steps
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Code: keep /data in the container; scrub HAGENT_HA_TOKEN and SUPERVISOR_TOKEN from os.environ after load_config; redact the token in log output (handler level); log when Supervisor discovery is skipped; sandbox self-check covers HAGENT_HA_TOKEN and the HA host of HAGENT_HA_URL.
2. Tests: log redaction (message, argument, traceback, child logger); token absent from bwrap argv, worker and test-run launch env, uv and git env.
3. Packaging in deploy/standalone/: rootful Podman Quadlet unit, env file template (mode 600), options.json example, AppArmor profile load, build from scripts/package-app.sh output.
4. Install on the test VM from the branch; checks: HA connection, app restart, WebSocket drop and reconnect, token absent from journal and API.
5. Docs: operator install guide (ASD-STE100), linked from README; changelog fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Code: logredact.py (handler-level redaction of the HA token, scrub of HAGENT_HA_TOKEN and SUPERVISOR_TOKEN from os.environ after load_config); log line when Supervisor discovery is skipped; sandbox self-check targets HAGENT_HA_URL and HAGENT_HA_TOKEN. Tests: app/tests/test_token_safety.py.
Packaging: deploy/standalone/ (rootful Podman 5.4 Quadlet unit, env template, options example, build.sh, make-seccomp.py, README guide). Podman's default seccomp refuses sethostname without CAP_SYS_ADMIN, so bwrap failed; make-seccomp.py allows only that call.
VM (Debian 13): image built from the branch; app connects to HA; restart keeps installation ID, link secret and zero agents; 100 s forward-hook drop of HA port 8123: disconnect after the 15 s PONG timeout, reconnect 11 s after the rule went away; sandbox self-check all pass; token count 0 in journal, ps, systemctl status and 17 API routes.
Open: AC #1 manual link (operator step) and the HA restart case (tested a WebSocket drop instead).

Review (r209): approve. Lead fixed S1-S3, N1, N4-N6. Merged into main; full check passed. Open for AC #1: the manual integration link and a live HA restart (both need the operator's OK).

2026-12-09 live: HA restart at 01:45 UTC; the VM install reconnected 23 s after HA answered again (outage 61 s), state cache reloaded. The operator approved the manual link; a second hagent config entry (source user) links to the VM install by IP address (HA does not resolve the VM .lan name), state loaded, link connections 1, revision 12.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app runs as a standalone install from the same image under Podman (Quadlet unit) on a Debian VM with HAGENT_HA_URL and a long-lived token (deploy/standalone/, guide in deploy/standalone/README.md). Supervisor dependencies are handled or reported; the token is redacted from logs and removed from the process environment (tests/test_token_safety.py). Live: connects to HA, reconnects after an HA restart and a network drop, sandbox checks pass, the integration links by hand.
<!-- SECTION:FINAL_SUMMARY:END -->
