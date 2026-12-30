---
id: TASK-293.13
title: Take the client address from a trusted proxy
status: Done
assignee: []
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 23:18'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 530000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: each operator who turns the login on. The login needs an HTTPS proxy, and from then on the app sees only the proxy.

Today: `ingress/guard.py:7-8` reads the TCP peer only. `deploy/standalone/README.md:683-687` says to put the proxy into `ingress.allowed_addresses`. So the address list has one entry, the log names the proxy, and no limit can count for each client (see the finding on the sign-in attempts).

Size: small to medium.

Source: code review of 2026-12-30, feature S13. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An option names the proxy addresses. Only a connection from one of them can give the client address.
- [x] #2 `ingress.allowed_addresses`, the log and the login limits use that address.
- [x] #3 A forwarded header from each other peer has no effect; a test covers it.
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The option ingress.trusted_proxies names the proxies that can give the client address. With no option, the app reads no forwarded header. The address check and the log lines use this address. No login limit for each address exists since TASK-292.33, so there was nothing to change there. No check with a real Tailscale Serve. On main in 8e9d55b8.
<!-- SECTION:FINAL_SUMMARY:END -->
