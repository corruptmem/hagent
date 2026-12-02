---
id: TASK-115
title: 'Skill library for building agents, attached to code agents by default'
status: To Do
assignee: []
created_date: '2026-12-02 02:05'
labels: []
dependencies:
  - TASK-109
priority: high
type: feature
ordinal: 158000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. Guidance on how to build agents that would not change if hagent changed goes into the shared skill library (design-code-first section 15, TASK-66.12), not into the app. Build the library mechanism for code agents: library skills served read-only (agents cannot write them), per-agent selection of library skills, and a default set for new agents; attach the default set to the three live code agents. Write the initial library skills: adapted from public sources with attribution and licence checked (karpathy-guidelines from forrestchang/andrej-karpathy-skills; systematic-debugging, verification-before-completion, writing-plans/milestones, test-driven-development from obra/superpowers, trimmed to what fits an unattended agent with no human pairing), plus our own: commit messages, keeping AGENTS.md short (findings and caveats go to knowledge/), validating an estimator or controller against independent evidence (never by matching another agent's outputs), choosing a model for a job. Every skill passes the harness skill scanner and stays harness-neutral (no hagent tool names; point to app skills for mechanics).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Library skills are served read-only to code agents through the harness Skills capability; an agent cannot change them from tools, shell or code
- [ ] #2 Per-agent selection of library skills and an installation default set for new agents; the live agents get the default set by migration; the UI shows which skills an agent has (read-only except the selection)
- [ ] #3 The initial library skills exist, each with source, licence and attribution for adapted ones, and none names a hagent tool
- [ ] #4 A test proves an attached library skill appears in the turn's catalogue and a detached one does not
- [ ] #5 Docs, an ADR note if the design changes, and a changes/ fragment; TASK-66.12 closed or updated
<!-- AC:END -->
