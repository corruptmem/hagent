---
id: TASK-264.3
title: 'hagent-default-template: a local test UI for the agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-23 03:55'
updated_date: '2026-12-23 21:29'
labels:
  - machine
dependencies: []
parent_task_id: TASK-264
ordinal: 405000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants to play with the agent on a workstation, as a part of a development and evaluation loop: change the prompt, a tool or the model, send messages, look at each step, and compare. It runs with no hagent, no machine and no Home Assistant. It lives in the repository and never reaches the published image. Agree the scope with the operator before the build.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One command starts the UI on a workstation with the real agent code
- [x] #2 The published image holds no file and no package of the UI
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. playground/ in the template repository: the real agent in a debian-slim container as root, and a small stand-in for hagent (hub.py) with the keys, the inbox and the page.
2. The stand-in keeps the HTTP form of the channel, so the agent code runs with no change.
3. mise run play starts it. The default model is openai/gpt-6-luna.
4. The image build cannot see the folder.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added playground/ to the template: the real agent in a debian-slim container and a small stand-in for hagent with a page. mise run play starts it. A headless browser test used the page: messages, model calls, a question, a second model, a new chat, an event, Stop, and phone width. API calls tested an access request, and a code change restarted the agent. The content test of the image names each file of /srv/agent and found nothing of the playground.
<!-- SECTION:FINAL_SUMMARY:END -->
