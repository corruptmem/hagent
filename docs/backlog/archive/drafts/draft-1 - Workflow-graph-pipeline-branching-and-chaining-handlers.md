---
id: DRAFT-1
title: Workflow-graph pipeline (branching and chaining handlers)
status: Draft
assignee: []
created_date: '2026-11-24 21:44'
labels: []
dependencies: []
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Idea from the user (2026-11-24), parked: replace the ordered handler chain with a graph where a step's output selects the next step, steps can pass enriched data on, and later maybe split and join. Open questions: per-node statistics, backtests, shadow agreement and rollback; how agents edit a graph safely; LangGraph as the engine. User: think about it later.
<!-- SECTION:DESCRIPTION:END -->
