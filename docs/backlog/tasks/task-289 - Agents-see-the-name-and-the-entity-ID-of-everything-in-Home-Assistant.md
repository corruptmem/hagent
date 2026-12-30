---
id: TASK-289
title: Agents see the name and the entity ID of everything in Home Assistant
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 02:29'
updated_date: '2026-12-30 05:48'
labels:
  - machine
dependencies: []
priority: high
type: feature
ordinal: 468000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A person talks about things by the name that they see in Home Assistant, and can rename an entity and its entity ID. An agent sees the names of its read scope only, and it does not always know the entity ID that Home Assistant uses now for its own outputs and inputs. So the agent and the person do not speak about the same thing. The operator asked on 2026-12-30 that agents see the friendly name and the current entity ID of everything in Home Assistant.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent can find each entity of Home Assistant by a part of its friendly name, its entity ID, its device or its area, also outside its read scope, and gets the current friendly name, entity ID, device, area and domain
- [x] #2 For an entity outside the read scope the answer has no state, no attributes and no history, and says that the agent cannot read it; a test proves this
- [x] #3 The lists of the own outputs and inputs of an agent show the entity ID and the friendly name that Home Assistant uses now, also after a person changed them
- [x] #4 A renamed entity shows its new name and entity ID with no restart, and an answer during an outage of Home Assistant says that it can be old
- [x] #5 hagent-cli has a command for the search, the output stays short with 5,000 entities, and the instructions of the default agent tell it to use the names that the person sees
- [x] #6 Each agent, also one with no access to Home Assistant, can also list the devices and the integrations: name, maker, model, area and the entities of a device; the name, domain and state of an integration entry; no agent sees a secret or the settings of an integration
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-30: the operator widened the scope: all agents see all devices, entities and integrations by default.

The helper report maps each criterion to named tests. With 5,017 entities, a whole search takes 11 to 67 ms. Two reviews by a model of another company; the author fixed the findings.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each agent can search all entities, devices and integrations of Home Assistant by the name that a person sees, also outside its read scope, and gets no state there. Landed on main as 12589592. Full check: 7130 passed, 105 skipped. Playground: 27 of 27, two runs, before the last merge, which added only backlog files. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
