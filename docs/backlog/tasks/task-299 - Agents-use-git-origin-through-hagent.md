---
id: TASK-299
title: Agents use git origin through hagent
status: In Progress
assignee: []
created_date: '2026-12-31 13:38'
updated_date: '2026-12-31 20:10'
labels:
  - observing
dependencies: []
priority: high
ordinal: 555000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An agent cannot take code that somebody pushed to GitHub, except from a public repository. hagent only pushes, and nothing tells the agent that GitHub moved. hagent becomes the origin of the repositories of a machine: the agent uses git fetch, git merge origin/main and git push origin main. hagent talks to GitHub with its own token, which never enters the machine. The user approved it on 2026-12-31.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An agent merges a commit from GitHub and pushes the result with plain git commands only
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-31: all three parts are on main (d38d900e). Criterion 1 is proven with a local git server only. It stays open until an agent did it with the real GitHub after the next update of the installation.
<!-- SECTION:NOTES:END -->
