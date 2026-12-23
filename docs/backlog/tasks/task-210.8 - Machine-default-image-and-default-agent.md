---
id: TASK-210.8
title: Machine default image and default agent
status: Done
assignee:
  - '@claude'
created_date: '2026-12-08 18:07'
updated_date: '2026-12-09 23:32'
labels:
  - machine
dependencies:
  - TASK-210.4
  - TASK-210.5
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 268000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Build the default image: Debian slim, systemd, Python, uv and a systemd unit with a small Pydantic AI agent on the channel model API, AG-UI chat and a shell tool. Ship starter instructions that tell the agent how it can add its own services, timers, web servers and a pure Python handler.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A new machine agent starts, answers the operator in the chat, and runs shell commands in its machine
- [x] #2 The agent adds its own systemd timer and the timer survives a machine restart (test or recorded check)
- [x] #3 The image build is reproducible and pinned
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Default agent: own uv project machine-agent/ (Python 3.13 of Debian 13; pydantic-ai-slim[ag-ui,openai,anthropic] 2.80.0, uvicorn). AG-UI on 127.0.0.1 via AGUIAdapter, history held on the server for each threadId (manage_message_history=server, JSON file per thread), model from GET /self, shell tool with timeout and output cap, PUT /ports/chat mode agui at start with retries, starter instructions (services, timers, web servers, a pure Python handler). Unit tests with FunctionModel.
2. Image: deploy/machine/image/build.sh. mmdebstrap in a builder container pinned by digest, Debian snapshot pinned by time (debian and debian-security), SOURCE_DATE_EPOCH. Packages: systemd-sysv, dbus, ca-certificates, curl, python3, python3-venv. Wheels offline with --require-hashes from a hashed lock; uv binary pinned by sha256. /opt/hagent/env for each service (service.d drop-in) and login shell (profile.d); /usr/bin/hagent symlink; agent unit enabled. Own metadata.yaml with a fixed date; new alias hagent-default. Build twice and compare the hashes.
3. Outer shell: config default image hagent-default and image_size_mib from the measured size; deploy README section 3.
4. VM: import the image; test_machine_incus on the default image: env in services and login shells, stock OpenAI SDK, stock Anthropic SDK and Pydantic AI with only a base URL change (metered; a spent budget gives 402 without retry), the default agent answers an AG-UI chat and runs a shell command, the agent adds a timer that survives a restart. Adapt the Perl AG-UI test.
5. Docs (design-machine as built, README), changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Spike TASK-210.1 (docs/research/2026-12-09-machine-runtime-spike.md): the images:debian/13 container image has no Python. The image needs: Python, the tmpfiles entry L+ /run/hagent - - - - /.hagent (if the channel uses /.hagent), the symlink /usr/bin/hagent -> /opt/hagent/hagent, and the proxy variables. Pin the base image by fingerprint (auto-update off) or build it with distrobuilder.

Spec TASK-210.2 (docs/design-machine.md, section 3.3): the image loads /opt/hagent/env for every service and login shell (base URLs, dummy keys 'hagent', HTTP(S)_PROXY, NO_PROXY=127.0.0.1,localhost,::1). The default agent serves AG-UI on a declared 'agui' port with Pydantic AI AGUIAdapter (pydantic-ai-slim[ag-ui], pin 2.80.0 or later) and declares it through /ports at start. Ports 3128 and 3180 are reserved.

Built (branch machine-image): machine-agent/ (default agent: Pydantic AI 2.80 AGUIAdapter on 127.0.0.1:8700, PUT /ports/chat mode agui with retries, model from HAGENT_AGENT_MODEL or the first model of GET /self, anthropic/ keys on the Anthropic path, shell tool with bash -lc, 120 s default and 600 s cap, 16 KiB output cut; history for each thread in /var/lib/hagent-agent with manage_message_history=server, appended under a lock; starter instructions /etc/hagent-agent/instructions.md). deploy/machine/image/ (build.sh, inside.sh, customize.sh, pins.env): mmdebstrap minbase from snapshot 20261208T000000Z in debian:trixie-slim by digest, wheels with --require-hashes from machine-agent/uv.lock, uv 0.13.0 by sha256, service.d and profile.d env loading, /usr/bin/hagent symlink, systemd-modules-load masked, empty machine-id, fixed hostname. Outer shell default image hagent-default (363 MiB unpacked; image_size_mib 512 kept).
Evidence: machine-agent 10 tests, ruff, strict mypy. Two clean builds byte-identical, fingerprint 4e4919b5e97a9a7b74b7ccbf37ed1027c5fb5dab4a135eb8641c33efc0b01aba (Incus import shows the same). VM test_machine_incus on hagent-default: 19/20; the default agent answers AG-UI chats over the forwarded port, runs a shell command, keeps the thread history; the agent adds a systemd timer through its shell tool, the timer is enabled and runs again after a machine restart. The one failure is the full-disk test: the revert test leaves the btrfs qgroups inconsistent, so the quota does not hold; after a rescan it passes alone (also on debian13 before the rescan it failed). The VM has no qgroup check timer installed.

Review (2026-12-09): merged into main (709265c7) with review fix d68d7685 (httpx2 in instructions.md; tar sets owner 0 and fixed modes). AC #3 evidence is stale: the fix changes the image fingerprint. To do: build twice on the VM (this checkout and a fresh clone with umask 022), compare the fingerprints, record the new value here, and re-import the image. Review leftovers L2/L3 are in a follow-up subtask of TASK-210.

2026-12-09 rebuild after review fix d68d7685: two builds, one from the main checkout (umask 002, files 664) and one from a fresh clone with umask 022 (files 644), gave the same fingerprint 5b741b9154e88369c07809c529acdb2f8e629634d7d71e35485706b29ae96cdb. Imported on the VM as hagent-default (Incus shows the same fingerprint); the old image 4e4919b5 is deleted.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Default machine image (pinned Debian snapshot, hashed Python packages, pinned uv) and default AG-UI agent with a shell tool. Verified: machine-agent tests, VM test of chat, shell and a systemd timer across a restart, and two byte-identical builds from checkouts with different umasks (fingerprint 5b741b91…). Follow-ups in TASK-210.11.
<!-- SECTION:FINAL_SUMMARY:END -->
