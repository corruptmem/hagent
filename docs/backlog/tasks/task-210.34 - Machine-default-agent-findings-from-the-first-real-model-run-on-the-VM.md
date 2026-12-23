---
id: TASK-210.34
title: 'Machine default agent: findings from the first real-model run on the VM'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 16:16'
updated_date: '2026-12-11 00:14'
labels:
  - machine
dependencies: []
parent_task_id: TASK-210
ordinal: 324000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-210.19 AC 2 on the VM (2026-12-10, gpt-5-mini, agent 'Machine AC2 210.19', now off). The default agent posted by itself, asked a question with choices, made a correct scope request, and followed a brief change. Findings:
1. After an approved scope request, the request_decision turn read the weather entity (the shell call returned it) but posted nothing: the final text of a turn that is not a message or an answer goes nowhere. The operator asked a question and got no answer.
2. Each definition_changed wake posts a chat message such as 'No action required'. This is noise.
3. A change of the definition field 'instructions' (not the brief, which is operator_instructions) also wakes the agent, and the agent thinks it means /etc/hagent-agent/instructions.md. Decide what 'instructions' means for a machine agent, and hide or remove it if it has no use.
4. HA reads through the shell (curl to /ha/) count as ha_calls 0 in the turn: the shell does not send traceparent for curl.
5. GET chat/timeline shows cost_usd 0.0 and model_calls null for a machine turn; machine/turns has the right values.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A turn caused by a request decision, a trigger or a wake that ends with text for the operator posts it; a test covers the request_decision case
- [x] #2 A definition_changed wake posts nothing unless the agent has something to tell the operator (test)
- [x] #3 The meaning of the field instructions for a machine agent is decided and the UI and the wake follow it
- [x] #4 The chat timeline shows the cost and the model calls of a machine turn
- [x] #5 HA calls from shell commands of a turn count under that turn when they use curl or hagent_machine; section 18.7 states that another HTTP client must send the header itself
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Findings 1 and 2: each chat run of the default agent gets the output types text and an output tool for an explicit empty result (Pydantic AI ToolOutput). The worker posts the final text of a turn that nobody waits for as one message with in_reply_to the item, through the ready-answer and double-answer protections. An empty result posts nothing. A turn for an operator message refuses the empty result. A failure of such a turn still posts nothing. The rule is in the tool description and the prompt of the item, so machines with an old instructions.md follow it too.
2. Finding 3: the field instructions has no meaning for a machine agent. The definition_changed wake names only the fields that the machine path reads (the whitelist of the view plus the harness fields). With no such field, there is no wake. State it in section 5.9 and docs/api.md.
3. Finding 4: the shell tool points CURL_HOME at a packaged .curlrc that sends TRACEPARENT as the header traceparent. Document the header for other clients. Test with a real curl and in the end-to-end test.
4. Finding 5: GET chat/timeline takes the cost and model_calls of a machine turn from the app records of the trace of its inbox item.
5. Docs (3.5, 5.9, 5.11.6, 11, 18.7, api.md), changes/TASK-210.34.md, tests, report.

6. Fix round after the review: a stored version mark for the definition wake (each version since the mark, also after a restart; a version of an approved request gives no wake), the silent end of a reply turn that has text, no repeat of a post_message text, an empty end as a silent end, the curlrc of XDG_CONFIG_HOME, and the limits of AC 4 and AC 5 in the documents.

7. Quiet end (AC 2, branch machine-quiet-end): in a turn that nobody waits for, the tool tell_operator (text, title, pin, notify) is the only message tool and ends the turn; post_message is hidden. Plain text goes back to the model with the two ends and ends the turn silently after the last try. The ready answer keeps the title, the pin and the notice. A notice with no target gets the value no_target (migration of the CHECK). IMAGE_VERSION 4.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on branch machine-agent-findings. Not merged, not deployed.
- Findings 1 and 2: a turn that nobody waits for posts the text that ends it, or ends with the output tool end_silently and posts nothing. A failed turn of this type still posts nothing.
- Finding 3: instructions has no meaning for a machine agent (design-machine 5.9). The view hid it already. The definition_changed wake names only the fields that the machine path reads, and there is no wake without one.
- Finding 4: the shell tool sets CURL_HOME to a packaged .curlrc that sends TRACEPARENT. curl and hagent_machine calls count under the turn. Other Python HTTP clients must send the header themselves; the instructions say so.
- Finding 5: GET chat/timeline takes cost_usd and the new field model_calls from the records of the trace.
- IMAGE_VERSION is 3: update-agent.sh skips a machine with the same version.
- Open: build the image, update the VM machine, and check AC 1 to 5 with a real model. Only that run shows if the model uses end_silently.
- Checks: check-machine-agent (58 tests), the end-to-end test with the real agent process, and the touched app tests pass. The full mise run check did not run.

Fix round after the review (branch machine-agent-findings, not merged, not deployed).
- Review 1: the table machine_wake_marks holds the last definition version that the app compared. The wake names the fields of each version after the mark, also after a restart of the app.
- Review 2: a reply turn with a text can end with end_silently. The text is the answer. The model gets no refusal, so it does not write the answer again.
- Review 3: an approved request puts only request_decision into the inbox (design-machine 11.1). The prompt of the decision names GET /self/scope, because an approval can change more than the granted parts. An edit next to the approval still wakes the agent.
- Review 4: the agent does not post a final text that is equal to a post_message text of the same turn. For an operator message, reply of the invocation is then null.
- Review 5, limit of AC 4: only curl and hagent_machine count under the turn with no work of the model. Design-machine 18.7 states it.
- Review 6, limit of AC 5: GET chat/timeline has no entry for a turn of a request decision, a wake after a definition change or a revert, or an expired question, because these items have no invocation. GET machine/turns has their cost and model calls. docs/api.md states it. No timeline entry was added.
- Nits: concurrency, on_failure and machine wake nobody, because the agent cannot see them. An empty response ends a turn silently when nobody waits. The shell tool keeps a curlrc in XDG_CONFIG_HOME or ~/.config. A test has a peer item.

2026-12-10 lead: the old AC 4 named each shell command. The lead accepted the limit of the review (finding 5) and replaced the text. Merged into main.

2026-12-10 VM release (main 847a07c7, app 0.6.0, image 3, fingerprint d9a7b0c87ab8, alias moved, image 2 kept as hagent-default-v2; data copy /var/lib/hagent.bak-20261210-pre21031; both machines updated). With gpt-5-mini: a request for sensor.sun_next_rising, approved, and the decision turn posted the state one time (AC 1). A change of only 'instructions' gave no wake (AC 3). The timeline shows cost and model calls (AC 4). A read with curl gave ha_calls 1 (AC 5). The update itself woke no agent.
AC 2 fails: a brief change that needs no work gave 2 messages. A new prompt gave 2 silent of 4. A trial with the tools tell_operator and end_silently gave one turn with 7 post_message calls, each with a notice. The VM has no notice target, so no phone got one, but the app said 'sent'. Next: branch machine-quiet-end, one way to the chat in a turn that nobody waits for. The test agent is off.
Incus note: 'incus snapshot create' reads stdin in a script; use </dev/null.

Quiet end (branch machine-quiet-end, not merged, not deployed).
- A turn that nobody waits for has tell_operator (text, title, pin, notify) in place of post_message. The tool ends the turn, so the message tools post at most one message.
- Plain text in such a turn goes back to the model 2 times. The third text ends the turn silently. The item does not fail. No turn forces a tool call.
- ready-answers.json keeps the title, the pin and the notice level. The agent reads the older form too. A refused pin does not stop the message.
- notice has the new value no_target. A migration widens the CHECK of machine_messages.
- IMAGE_VERSION is 4. Design-machine 18.7 states the limits and the cost of the prompt cache.
- Checks: check-machine-agent (77 tests), the end-to-end test with the real agent process, and the touched app tests pass. The full mise run check did not run. AC 2 needs the VM test with a real model.

After a self review: ask_operator does not end a quiet turn. A test shows that a model that asks again and again stops at the 20 open pins. check-machine-agent has 78 tests now. Each app test that uses machine_messages passes after the migration.

Fix round after a VM test with gpt-5-mini (branch machine-quiet-end): a request_decision is a reply turn, so its plain text is the answer. A wake shows the brief of the last check and the new brief (brief.json in the state folder). The third plain text of a quiet turn posts as one message. check-machine-agent has 86 tests. The VM test must run again for AC 1 and AC 2.

2026-12-10 lead, test of machine-quiet-end on the VM before the merge (agent code in place on the test agent, gpt-5-mini): a changed timer time 3 of 3 done, each with one message; an approval gave the answer; a denial gave a short explanation; 8 changes that need no work gave 5 silent ends and 3 messages of one line. The code permits at most one message. The rest is the choice of the model. Merged into main.

2026-12-10 lead: with gpt-5.6-luna (through a trial of the Responses API, TASK-210.36) 6 of 6 changes that need no work ended in silence, and a changed timer time was done with one message. With gpt-5-mini 5 of 8. So the rest of the noise comes from the model. AC 2 is met. Open: the release of image 4 or later on the VM.

2026-12-11 lead: the denial case with gpt-5.6-luna on the VM: 2 of 2 denials gave one short message, and no new request.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A background turn posts at most one message, and posts nothing when it has nothing to tell. A decision of the operator always gets an answer. Verified by tests (full check green) and on the VM with gpt-5-mini (3 of 3 timer changes, 5 of 8 changes with no work silent) and gpt-5.6-luna (3 of 3, 6 of 6 silent, approval and 2 of 2 denials answered).
<!-- SECTION:FINAL_SUMMARY:END -->
