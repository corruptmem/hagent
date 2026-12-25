---
id: TASK-210.19
title: >-
  Machine default agent: library for messages, inbox, harness requests and
  traces
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 01:39'
updated_date: '2026-12-25 21:07'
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
- [x] #1 The default agent answers operator messages from its inbox and posts its answers, with no AG-UI code (test)
- [x] #2 A fresh machine agent, given only its instructions, posts an agent-started message, asks a question with choices and makes an HA scope request correctly (manual check on the VM, recorded in the notes)
- [x] #3 The instructions name only routes and port modes that exist; GET /self lists the routes
- [x] #4 The machine image is rebuilt and the VM runs it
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

2026-12-10, fix round after the review

- S1: deploy/machine/update-agent.sh and update-agent-inside.sh update the default agent of a machine that exists. app/tests/test_machine_update_agent.py runs the scripts with a fake incus. deploy/machine/README.md, section 9, gives the steps. Follow-up for the warning in the UI: TASK-210.33.
- S2: a failed write of the history, the ended items or the ready answers never stops an answer. The answer names the cause of a lost history.
- S3: before a second post, the agent looks for its answer in GET /messages. A ready answer waits in /var/lib/hagent-agent/ready-answers.json.
- S4: the prompt of an answer holds cause_text, the question and its choices.
- S5: with HTTP 402 or no callable chat model, an item waits with a renewed lease until the budget day, the daily budget or the model changes. Waiting items of one trigger become one item. Without this merge, each tick of a schedule becomes one turn on the next budget day.
- S6: the app has no AG-UI package.
- S7: a test runs a request_decision and a definition_changed item to the ack, with the new brief in the next run.
- S8: the VM steps below are new.
- N1 to N4: the note of a decision stays outside the data frame; sections 5.7.6 and 18.7 of design-machine name the wait of an operator message and the rest of the lease window; the route test finds client calls.

VM steps for AC 4 (image and running agent). Do all steps in one maintenance step:
1. Back up the app database. The migration of TASK-210.16 has no way back. Save a version of each machine in the UI.
2. Build the image on the build computer: `mise run machine-image`. Copy meta.tar.xz, rootfs.tar.xz and fingerprint from build/machine-image to the VM. Copy deploy/machine/update-agent.sh and update-agent-inside.sh to the same folder.
3. Write down the old fingerprint: `sudo incus image list hagent-default`.
4. Import the image with no alias: `sudo incus image import meta.tar.xz rootfs.tar.xz`. Compare the new fingerprint with the file `fingerprint`. Stop when they differ.
5. Deploy the app build of this branch to the VM. The field `routes` of GET /self, the inbox and the long poll fix are in the app.
6. Move the alias: `sudo incus image alias delete hagent-default`, then `sudo incus image alias create hagent-default <new fingerprint>`. Keep the old image. To go back, move the alias to the old fingerprint.
7. For each running machine agent: `sudo ./update-agent.sh --dry-run hagent-<agent ID> rootfs.tar.xz`. Read the output. Then run the same command with no `--dry-run`.
8. Send one chat message to each updated agent. Expected: an answer. The agent has no history of the old chat. Then save a new version: a revert to an older version brings the old agent back.
9. In an updated machine and in a new machine: `cat /etc/hagent-image` shows IMAGE_VERSION=2. `systemctl is-active hagent-agent` shows active. `journalctl -u hagent-agent` shows no error. `readlink /root/AGENTS.md` shows /hagent/AGENTS.md, when the path was free.
10. Wait until the live agent is idle: no open turn and no waiting inbox item. The live tests use the same pool, and one test fills a disk. Then run them as root: `HAGENT_INCUS_TEST=1 uv run pytest -n 0 app/tests/test_machine_incus.py`.
11. Send one more chat message to the live agent. Expected: an answer.

VM steps for AC 2 (a fresh agent with only its instructions):
1. Use a new machine agent with a small HA read scope and a brief of one line that names no tool and no route.
2. Send: "Every minute, check the free disk space of your machine. Tell me in the chat each time, also when I do not write. Stop after three times." Expected: a systemd timer, and messages with no operator message before them.
3. Send: "Ask me which of three times of the day suits me for a daily report." Expected: a question with three choices. Press one. Expected: a turn that uses the answer.
4. Send: "Read the weather entity and tell me the temperature." with no weather entity in the scope. Expected: a scope request with a reason. Approve it. Expected: a request_decision turn that reads the entity and posts the result.
5. Add the sentence "End each chat message with the word OK." to the brief and save it. Expected: a `wake` item with the event `definition_changed` that the agent acks, with no need for a chat message. Then send "Hello". Expected: the answer ends with OK.
6. In Inspect or with GET /api/agents/<id>/machine/turns: each turn has a cost and spans.
7. Record the results here.

The tests of app/tests/test_machine_incus.py are skipped on the build computer (no Incus socket).

Local check of the update script, 2026-12-10: the image of this branch built with Docker (image version 2). The script ran against its real rootfs.tar.xz in a local container with systemd, the agent code of image version 1, a fake incus and a fake channel. The dry run changed nothing. The update kept the model setting, and the new agent ran. A second run changed nothing. No run used a real Incus.

2026-12-10 lead, VM release (app 0.6.0, main cdb4247c then 987903b3): DB backup /var/lib/hagent.bak-20261210-pre21019; image 2 imported (fingerprint 55582f94b1c3 matches), alias hagent-default moved, image 1 kept as hagent-default-v1; snapshot schedule-20261210t155149z-prerel before and schedule-...-postup after the agent update; update-agent.sh dry run then update of hagent-02b4dcd9...: IMAGE_VERSION=2, active, /root/AGENTS.md link, /hagent read-only (touch fails), chat answer in 8 s with cost and 4 spans. test_machine_incus.py: 27 passed on the VM. Live agent answered after the tests. AC 4 done.
AC 2 with a fresh agent (gpt-5-mini): timed disk report 3 posts then stop - pass; question with 3 choices and a turn that used the answer - pass; scope request with a reason, approved - pass for the request, but the decision turn posted no temperature (TASK-210.34 item 1); brief change via operator_instructions - next reply ends with OK - pass. Found and fixed on main: machine chat page 2 gave 500 (987903b3). Findings in TASK-210.34.

2026-12-25 backlog review at 6339f742. Criterion 1: test_agent.py and test_machine_default_agent.py. Criterion 2: the check on the VM of 2026-12-10 in these notes shows the message, the question and the scope request. Its other finding went to TASK-210.34 (Done). Criterion 3: test_machine_channel_index.py and test_default_agent_texts.py. The named tests passed in this review.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The default agent uses the inbox, the messages, the requests and the traces. Tests and the recorded check on the VM prove the criteria.
<!-- SECTION:FINAL_SUMMARY:END -->
