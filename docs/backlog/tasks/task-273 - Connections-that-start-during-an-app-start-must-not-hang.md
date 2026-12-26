---
id: TASK-273
title: Connections that start during an app start must not hang
status: Done
assignee:
  - '@claude'
created_date: '2026-12-26 03:09'
updated_date: '2026-12-26 16:20'
labels: []
dependencies: []
priority: high
type: bug
ordinal: 440000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-26 two connections hung after a deployment. Podman holds each published port with its own listening socket for a moment before it forwards the port to the container. A connection of that moment gets no answer and no error. HA waited 5 minutes for the link. A browser WebSocket hung for 18 minutes, and it blocked the new WebSockets of the other tabs, because a browser opens the WebSockets to one address one at a time.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The integration gives up a link attempt with no answer after 10 seconds and tries again
- [x] #2 The UI gives up a change-event socket that does not open, also in a hidden tab, and tries again
- [x] #3 The install closes the connections that Podman accepted before it forwarded the port, and closes no working connection
- [x] #4 Tests prove the two client limits, and a trial with a real Podman container proves the third point
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Integration: a time limit around the WebSocket handshake in link.py. 2. UI: the watch of events.ts also ends a socket that does not open in a hidden page. 3. Install: reproduce with a separate container, then a step after the start in the Quadlet unit. 4. Docs, CHANGELOG fragment, full check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Trial on a real host with Podman 5.4.2, 1,001 published ports and a systemd unit: without the step 24 and 23 connections hung, with the step 0 and 0. Each run had 997 or 998 answered connections. The full check passed. Not deployed.

Deployed on 2026-12-26: the HA integration at 16:13 UTC, the app at 16:17 UTC (commit d215b161). The app was down for 106 seconds. The link, the migrations and the entities are good after the change. No light and no connected program exists on the live system yet.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The integration limits the WebSocket handshake to 10 s. The UI gives up a change-event socket that does not open in 15 s, also in a hidden tab. The Quadlet unit closes the connections that Podman accepted before it forwarded the port. Unit tests prove the client limits, and a trial with a real container proves the step of the unit.
<!-- SECTION:FINAL_SUMMARY:END -->
