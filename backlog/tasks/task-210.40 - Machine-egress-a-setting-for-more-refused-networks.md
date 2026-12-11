---
id: TASK-210.40
title: 'Machine egress: a setting for more refused networks'
status: To Do
assignee: []
created_date: '2026-12-11 16:30'
labels:
  - machine
  - security
dependencies: []
parent_task_id: TASK-210
type: feature
ordinal: 338000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The egress proxy refuses private addresses and the networks on the interfaces of the sandbox host. It does not know the public address of the home router, other IPv6 networks of the home, or an own NAT64 prefix of the home. A listed name with such an address can reach a service of the home. Add one setting with more networks to refuse, for all machine agents. Found in the build and the review of TASK-210.39.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator sets a list of networks, and the proxy refuses each address in them, also for open connections after a change (test)
- [ ] #2 An IP literal in the list of an agent still permits its one address
- [ ] #3 The documents tell the operator which networks to add
<!-- AC:END -->
