---
id: TASK-281.2
title: >-
  Playground: the real hagent with a throwaway Home Assistant and the default
  agent in containers
status: Done
assignee: []
created_date: '2026-12-29 06:25'
updated_date: '2026-12-29 08:38'
labels:
  - machine
  - tooling
  - frontend
dependencies: []
parent_task_id: TASK-281
priority: high
ordinal: 456000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
One command starts the real app, the real web UI, the real hagent-cli, a Home Assistant with demo entities and the default agent on one computer. A developer uses it to test how an agent works with hagent: chat, questions, requests, entities, triggers, rooms and inboxes. Everything is thrown away at the end. The machine of an agent is an ordinary container that shares the channel folder with the app. A small stand-in answers the calls that the app makes to Incus. It replaces the idea of TASK-264.5, a complete mock of the contract.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One command starts all parts from a fresh clone, and prints one address; no step by hand in Home Assistant is necessary
- [x] #2 The hagent integration runs in a real Home Assistant with demo entities, and the state lives in memory or in a volume that the stop deletes
- [x] #3 In the web UI, a person makes an agent, chats with it, approves a request for access to a demo light, and the agent then switches that light
- [x] #4 An entity that the agent makes shows in Home Assistant, and a change of a demo entity can wake the agent
- [x] #5 hagent-cli in the agent container is the real program, and every channel route goes to the real app
- [x] #6 The app has no code that exists only for the playground, apart from settings that a normal install can also use
- [x] #7 It can run with no model key and no cost: a scripted model answers, and an automatic test uses it to prove the criteria above
- [x] #8 A change of the agent source restarts the agent, and a change of the app or the UI needs one documented step at most
- [x] #9 The page listens only on this computer by default; model keys never reach the agent container
- [x] #10 The README says what differs from a real machine
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
mise run playground starts the real app, web UI, hagent-cli and default agent with a throwaway Home Assistant 2026.11.1 in containers, with no key and no step in HA. Landed as 0e74dff3; the full check passed in 107.9 s. mise run playground:test proves the flow with a scripted model: 17 of 17, about 3 minutes; it is not in mise run check. A reviewer started it from a new clone. A start with built images takes 25 to 43 s. The machines are four ordinary containers with no network; a stand-in answers the Incus calls. The one change of the app is the option machine.image_origins, empty by default. An early version sent unauthenticated GET requests to a Home Assistant of the home network for about 5 minutes; now the containers have an internal network, names that no other network resolves, and a proof of the throwaway HA before the first write. Accepted limits, in the README: the container door can reach its host, and Settings accepts a key in the scripted mode. Reviewed by Codex Astra in two rounds; the lead read the last small fixes. Not checked: a real model with a real key, podman, Docker on Mac or Windows. Open idea: a recorder of the model calls that replaces hub.py.
<!-- SECTION:FINAL_SUMMARY:END -->
