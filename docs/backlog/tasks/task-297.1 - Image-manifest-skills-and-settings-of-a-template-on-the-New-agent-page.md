---
id: TASK-297.1
title: 'Image manifest: skills and settings of a template on the New agent page'
status: In Progress
assignee: []
created_date: '2026-12-31 03:12'
labels: []
dependencies: []
parent_task_id: TASK-297
priority: high
type: feature
ordinal: 549000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A template cannot tell hagent which skills and settings it has. A manifest file gives them. It is in the image at /etc/hagent-manifest.json and beside the image in the release, at the image address with .manifest.json at its end. So the page can read it without the download of the image. The choices are a part of the definition (machine.template), so versions, copies and exports keep them. The machine gets them in /hagent/run/template.json.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The image check returns the manifest of a release, and says so when an image has none; an image with no manifest works as before
- [ ] #2 The New agent page shows the skills with a switch each and the settings with a control each, and the create stores the choices in the definition
- [ ] #3 The operator can change the same choices later on the page of the agent, and the machine gets the new /hagent/run/template.json
- [ ] #4 After the download, the manifest in the image must be the same as the one that the page showed; else the create fails
- [ ] #5 The manifest is untrusted: tests prove the limits of size, count and types, plain-text labels, and a clear error for a bad manifest
- [ ] #6 The design document has the format and the rules, and docs/api.md has the routes
<!-- AC:END -->
