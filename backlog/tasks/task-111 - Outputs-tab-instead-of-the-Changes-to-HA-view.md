---
id: TASK-111
title: Outputs tab instead of the Changes to HA view
status: In Progress
assignee:
  - '@builder-111'
created_date: '2026-12-02 01:17'
updated_date: '2026-12-02 02:04'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New table output_writes (timestamp migration): one row for each live write (change and confirmation) and each shadow write of an output, with the invocation ID. At most 2000 rows for each output; delete the rows with the output and the agent.
2. set_values takes invocation_id (output.set and the code runtime pass it). shadow.insert records output rows too.
3. API: GET api/agents/{id}/outputs gets required kinds, the latest live and shadow write and a freshness state. New GET api/agents/{id}/outputs/{key}/history (paged, before cursor). Audit filter to leave out output.set for the Other HA actions list. docs/api.md.
4. Frontend: Outputs tab in place of Changes to HA (agent route /changes redirects to /outputs). Output list, history with SVG chart for numbers and a list otherwise, invocation links, shadow marks, Other HA actions list. help.ts texts. 360 px check.
5. Tests (pytest touched files, vitest), changes/TASK-111.md, commit.
<!-- SECTION:PLAN:END -->
