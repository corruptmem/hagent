---
id: TASK-111
title: Outputs tab instead of the Changes to HA view
status: To Do
assignee: []
created_date: '2026-12-02 01:17'
labels: []
dependencies:
  - TASK-108
  - TASK-105
priority: medium
type: feature
ordinal: 154000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator feedback 2026-12-02: the 'Changes to HA' view works poorly. Replace it with an Outputs tab for each agent: one row per declared output with its name, the HA entity, its type and unit, whether it is required (TASK-108) and for which sources, live or shadow, the most recent value and when it was written (and by which invocation), and a freshness state (fresh, stale, missing, unavailable). Clicking an output opens its history: values over time (a chart for numeric outputs, a list otherwise) with links to the invocations that wrote them, shadow writes marked. HA writes that are not declared outputs (service calls) stay visible in a separate 'Other HA actions' list in the same tab. Follow the operator UI preferences: plain, no long help text, no raw JSON by default, works on a phone.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Outputs tab lists every declared output with entity, type/unit, required flag and sources, live/shadow, latest value, written time and invocation link, and freshness state
- [ ] #2 Clicking an output shows its history with a chart for numeric values and a list otherwise; each point links to its invocation; shadow writes are marked
- [ ] #3 Other HA actions (service calls that are not outputs) are listed separately in the tab; the old Changes to HA view is removed or redirects
- [ ] #4 The API serves the latest value and history per output efficiently (paged); tests for the API and the UI
- [ ] #5 Works at 360 px; a changes/ fragment
<!-- AC:END -->
