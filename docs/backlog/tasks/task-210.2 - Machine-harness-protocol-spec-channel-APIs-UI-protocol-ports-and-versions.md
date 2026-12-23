---
id: TASK-210.2
title: 'Machine harness protocol spec: channel APIs, UI protocol, ports and versions'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:06'
updated_date: '2026-12-09 03:14'
labels:
  - machine
  - protocol
dependencies: []
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
priority: high
type: docs
ordinal: 262000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Write docs/design-machine.md in ASD-STE100: the channel paths and their standard API subsets (OpenAI and Anthropic model APIs, HA REST and WebSocket subset, outputs, self and agents, A2A, ports, AG-UI and MCP Apps for the operator UI, versions and backup), the error model, the limits, the port modes and the version and revert model. Check the current AG-UI, A2A and MCP Apps specs and pin their versions.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The spec covers each channel path with request, response and error shapes, and the scope and budget rule of each
- [x] #2 The spec names the pinned versions of AG-UI, A2A and MCP Apps, and records the choice of MCP Apps or A2UI
- [x] #3 The operator accepts the spec
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the ADRs of 2026-12-08 with their notes, the spike report (TASK-210.1), design.md 6.3/8/11/17/19, link.md and the notes of 210.3 to 210.8.
2. Research: pin current AG-UI, A2A, MCP Apps and A2UI versions; find the subset of the OpenAI and Anthropic APIs that Pydantic AI and the official SDKs use, and the subset of the HA REST and WebSocket APIs that common HA client libraries use.
3. Write docs/design-machine.md (ASD-STE100): terms, transport (socket per machine, /run/hagent, /opt/hagent, egress proxy), common error model, each channel path with request, response, error, scope and budget rules, limits, port modes, versions and revert with /mnt/broken, observability, availability check, pinned versions, the MCP Apps or A2UI choice, and open operator decisions.
4. Add the follow-ups of the spec as notes on TASK-210.3 to 210.8.
5. Commit on branch machine-spec. AC #3 (operator acceptance) stays open.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): the runtime is Incus system containers with no network interface. Specify: the channel as one host directory for each machine with its own socket (the socket can identify the agent without a token), the socket mode, and the path in the machine (/run/hagent via raw.lxc pre-mount, or /.hagent with a tmpfiles symlink); the egress proxy in the machine at http://127.0.0.1:3128 (HTTP_PROXY, HTTPS_PROXY); /bin/hagent as /opt/hagent (read-only directory) with the image symlink /usr/bin/hagent.

Wrote docs/design-machine.md. Checked AC #1 by review: the summary table of section 5 gives each path its scope and budget rule; sections 5.1 to 5.8 give the request, response and error shapes; section 4 maps every code into each native shape. Checked AC #2: section 12 pins AG-UI 1.0, A2A 1.0.1, MCP Apps 2026-01-26 (MCP core 2026-07-28) with links and dates, and records MCP Apps over A2UI 1.0 with reasons. Research of 2026-12-09 read pydantic-ai-slim 2.80.0, openai 3.66.0, anthropic 2.18.0, homeassistant-api 6.2.0, hass-client 1.4.1, appdaemon 4.5.16 and the Node-RED HA nodes 0.85.2. Unverified items are marked in the spec. Open operator decisions D1-D3 are in section 17. Follow-ups are notes on TASK-210.3 to 210.8. AC #3 (operator acceptance) stays open.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
docs/design-machine.md: the machine harness protocol spec (transport, error model, every channel path with scope and budget rules, limits, inbound agent endpoints over AG-UI/A2A/MCP, port modes, browser origins, egress proxy, versions and revert, observability, availability, pinned versions). The operator accepted it on 2026-12-09; the ADR has a note.
<!-- SECTION:FINAL_SUMMARY:END -->
