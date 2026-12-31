---
id: TASK-304
title: >-
  Room behaviour tests: play the scenes on the playground and delete the
  stand-ins
status: Done
assignee: []
created_date: '2026-12-31 22:02'
updated_date: '2026-12-31 23:25'
labels:
  - template
  - playground
dependencies: []
priority: medium
ordinal: 564000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
components/default-template/scenes has 21 scripted talks that show if an agent speaks, reacts or stays quiet in a room, with real models. It has its own stand-in of hagent and its own hagent-cli, from the time when the template was a repository of its own. The playground now runs the real hagent. Play the talks there, delete the stand-ins, and use a name that nobody mixes up with the scenes of Home Assistant.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One command plays all 21 talks against the real hagent of a playground of its own and writes the report: replied, reacted, quiet, asked, acted, cost and each transcript
- [x] #2 The options stay: choice of talks, tries, model, cost limit, and a fake model with no key and no cost
- [x] #3 The cost limit stops new model calls, and no key gets into a report
- [x] #4 The stand-in of hagent, the copy of hagent-cli and their tests are gone. The total number of lines goes down by at least 40 percent
- [x] #5 The name scenes is gone from the commands, the folders and the documents
- [x] #6 The run never reaches a real Home Assistant and does not touch the shared playground
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
mise run room-tests plays the 21 talks on the real hagent in a playground of its own (project hagent-room-tests) and writes the report. The scenes folder with its stand-ins of hagent, hagent-cli and the model is gone: 3,740 lines before, 1,519 now. A real run with gpt-6-luna, one try each, cost 0.05 USD: 17 of 21 talks as expected. Not as expected: one thank-you got a reply, the agent stayed quiet at two pieces of news, and OpenAI refused one call. With one try these are observations, not rates. Landed as df9f30ef. No review by another model; the lead read the clean-up and the handling of the key. Found: an agent that starts just after a deletion waits about 37 s for a free machine.
<!-- SECTION:FINAL_SUMMARY:END -->
