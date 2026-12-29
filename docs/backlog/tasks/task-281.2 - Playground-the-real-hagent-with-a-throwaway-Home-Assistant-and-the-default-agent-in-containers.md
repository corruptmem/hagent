---
id: TASK-281.2
title: >-
  Playground: the real hagent with a throwaway Home Assistant and the default
  agent in containers
status: To Do
assignee: []
created_date: '2026-12-29 06:25'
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
- [ ] #1 One command starts all parts from a fresh clone, and prints one address; no step by hand in Home Assistant is necessary
- [ ] #2 The hagent integration runs in a real Home Assistant with demo entities, and the state lives in memory or in a volume that the stop deletes
- [ ] #3 In the web UI, a person makes an agent, chats with it, approves a request for access to a demo light, and the agent then switches that light
- [ ] #4 An entity that the agent makes shows in Home Assistant, and a change of a demo entity can wake the agent
- [ ] #5 hagent-cli in the agent container is the real program, and every channel route goes to the real app
- [ ] #6 The app has no code that exists only for the playground, apart from settings that a normal install can also use
- [ ] #7 It can run with no model key and no cost: a scripted model answers, and an automatic test uses it to prove the criteria above
- [ ] #8 A change of the agent source restarts the agent, and a change of the app or the UI needs one documented step at most
- [ ] #9 The page listens only on this computer by default; model keys never reach the agent container
- [ ] #10 The README says what differs from a real machine
<!-- AC:END -->
