---
id: TASK-321
title: Standard allow list of developer hosts for the web access of agents
status: Done
assignee: []
created_date: '2027-01-01 18:37'
updated_date: '2027-01-01 20:00'
labels: []
dependencies: []
priority: medium
type: feature
ordinal: 583000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The page for a new machine agent offers only the two hosts of PyPI. An agent that uses npm, apt, cargo, NuGet or GitHub must ask for each host. The operator wants one standard allow list of the common package managers and developer sites. An agent does not copy the hosts: its permissions refer to the list, so a change of the list applies to each agent that uses it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 hagent has one standard allow list with the common package managers and developer sites; the operator can see and change it in the settings and go back to the built-in list
- [x] #2 The permissions of an agent hold one switch for the standard list, not copies of its hosts; a new agent has it on, an agent that exists keeps what it has until a person turns it on
- [x] #3 A change of the list applies to each agent that uses it with no change of the agent: a removed host is refused and its open connections close
- [x] #4 Only a person can change the list or the switch; GET /self and permissions.json show the agent what it can reach
- [x] #5 On the playground, a new agent installs a package with pip, npm, apt and cargo and clones from GitHub with no request
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
One standard list of developer hosts in a setting, and one switch in the permissions of an agent that refers to it. A change applies at once with no new version. Reviewed by a second model, 4 findings fixed. Landed as 22edfa41. On the playground a new agent used pip, npm (from nodejs.org), apt, cargo (from rustup), NuGet and a GitHub clone with no request, and example.com stayed refused. Not live.
<!-- SECTION:FINAL_SUMMARY:END -->
