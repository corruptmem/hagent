---
id: TASK-210.19
title: >-
  Machine default agent: library for messages, inbox, harness requests and
  traces
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-10 15:15'
labels:
  - machine
dependencies:
  - TASK-210.16
  - TASK-210.17
  - TASK-210.18
parent_task_id: TASK-210
ordinal: 299000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Change the default agent of the machine image for ADR docs/decisions/2026-12-10-split-the-machine-channel-into-messages-harness-requests-and-traces.md. Remove the Pydantic AI AG-UI adapter. Add a small Python library in the image: post a message (and extend a draft), ask a question with choices, read the inbox, make a harness request. Turn on the OTel instrumentation of Pydantic AI to the channel endpoint. Rewrite /etc/hagent-agent/instructions.md: describe these routes, remove the ui and api port modes until TASK-210.6 builds them (an agent tried mode ui on 2026-12-10 and failed). GET /self names the routes. Covers TASK-210.11 (history bound, port declaration retry) where it still applies.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default agent answers operator messages from its inbox and posts its answers, with no AG-UI code (test)
- [ ] #2 A fresh machine agent, given only its instructions, posts an agent-started message, asks a question with choices and makes an HA scope request correctly (manual check on the VM, recorded in the notes)
- [ ] #3 The instructions name only routes and port modes that exist; GET /self lists the routes
- [ ] #4 The machine image is rebuilt and the VM runs it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Library hagent_machine (machine-agent/src, httpx2, sync): post, draft, step, ask, inbox with ack and result, request_ha_scope, trace_context, ChannelError. Each call sends traceparent from the OTel span, the item context, or the variable TRACEPARENT.
2. Default agent: replace server.py (AG-UI) with a loop. It reads the inbox with a long poll, renews the leases, and handles one chat-lane item at a time. Invocations run beside the chat, each with no chat history, until their deadline.
3. An operator message or answer gets one answer (draft that grows, then final, then ack). A failure posts its cause. A failed item of another kind goes back to the inbox, and Report shows it after 5 attempts. A local list of ended item IDs stops a second answer.
4. Tools: shell (with a one-line summary that becomes the step), post_message, ask_operator, request_ha_scope. The shell gets TRACEPARENT.
5. Each run reads /hagent/brief.md (else operator_instructions of GET /self) and loads /hagent/skills with the Skills capability of pydantic-ai-harness 0.80.0. An untrusted skill gets a lower authority.
6. History bound: TieredCompaction (ClearToolResults, SlidingWindowCompaction) at HAGENT_AGENT_HISTORY_TOKENS. This covers TASK-210.11 AC 1. AC 2 does not apply: the agent declares no port.
7. Traces: OTel SDK, BatchSpanProcessor, OTLP HTTP exporter, instrumentation of Pydantic AI, httpx2 hook with traceparent on model calls.
8. App: GET /self lists the routes from the router of the channel. Tests: each route has a text, and the instructions name only routes and port modes that exist.
9. Image: both packages, unit, defaults, /hagent, /root/AGENTS.md, IMAGE_VERSION 2. Local build with Docker.
10. Tests: machine-agent unit tests with a fake channel; app/tests end-to-end test that runs the real agent process against the real channel, inbox and trace store with a fake provider; live tests back in test_machine_incus.py.
11. Documents: design-machine 3.5, 5.4, 5.11.6, 18.7; changes/TASK-210.19.md; VM steps for AC 2 and AC 4 in the notes.

12. Fix round after the review: deploy/machine/update-agent.sh with a dry run; an answer survives a failed save, a lost response and a long outage; the prompt of an answer names its question; an item with no budget or no model waits with a renewed lease; remove AG-UI from the app dependencies; tests for request_decision and definition_changed; new VM steps.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10, build (branch machine-default-agent)

AC 1: covered by machine-agent/tests/test_agent.py and app/tests/test_machine_default_agent.py (the real agent process against the real channel). AC 3: covered by app/tests/test_machine_channel_index.py. AC 2 and AC 4 are open: the lead does them on the VM.

VM steps for AC 4 (image):
1. Deploy an app build of this branch to the VM. The field `routes` of GET /self and the long poll fix are in the app.
2. Build the image: `mise run machine-image`. Copy build/machine-image/meta.tar.xz and rootfs.tar.xz to the VM.
3. On the VM: `sudo incus image alias delete hagent-default`, then `sudo incus image import meta.tar.xz rootfs.tar.xz --alias hagent-default`. The old image stays without the alias. To go back, point the alias at the old fingerprint.
4. A machine that exists keeps its old root disk and its old AG-UI agent. Create a new machine agent in the UI.
5. In the new machine: `cat /etc/hagent-image` shows IMAGE_VERSION=2. `systemctl is-active hagent-agent` shows active. `journalctl -u hagent-agent` shows no error. `readlink /root/AGENTS.md` shows /hagent/AGENTS.md.
6. Run the live tests on the VM as root: `HAGENT_INCUS_TEST=1 uv run pytest -n 0 app/tests/test_machine_incus.py`.

VM steps for AC 2 (a fresh agent with only its instructions):
1. Use a new machine agent with a small HA read scope and a brief of one line that names no tool and no route.
2. Send: "Every minute, check the free disk space of your machine. Tell me in the chat each time, also when I do not write. Stop after three times." Expected: a systemd timer, and messages with no operator message before them.
3. Send: "Ask me which of three times of the day suits me for a daily report." Expected: a question with three choices. Press one. Expected: a turn that uses the answer.
4. Send: "Read the weather entity and tell me the temperature." with no weather entity in the scope. Expected: a scope request with a reason. Approve it. Expected: a request_decision turn that reads the entity and posts the result.
5. In Inspect or with GET /api/agents/<id>/machine/turns: each turn has a cost and spans.
6. Record the results here.

Local checks: the image builds with Docker, and its agent starts from the root file system. The tests of app/tests/test_machine_incus.py are skipped here (no Incus socket). Their chat helpers ran against the real agent process with no machine.
<!-- SECTION:NOTES:END -->
