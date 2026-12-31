---
id: TASK-297.1
title: 'Image manifest: skills and settings of a template on the New agent page'
status: Done
assignee: []
created_date: '2026-12-31 03:12'
updated_date: '2026-12-31 06:25'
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
- [x] #1 The image check returns the manifest of a release, and says so when an image has none; an image with no manifest works as before
- [x] #2 The New agent page shows the skills with a switch each and the settings with a control each, and the create stores the choices in the definition
- [x] #3 The operator can change the same choices later on the page of the agent, and the machine gets the new /hagent/run/template.json
- [x] #4 After the download, the manifest in the image must be the same as the one that the page showed; else the create fails
- [x] #5 The manifest is untrusted: tests prove the limits of size, count and types, plain-text labels, and a clear error for a bad manifest
- [x] #6 The design document has the format and the rules, and docs/api.md has the routes
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app reads the manifest of an image and shows its skills and settings on the New agent page and later on the page of the agent. The machine gets the choices in /hagent/run/template.json. A walk through the pages with real models proved the create, a later change, no manifest, a broken manifest and a manifest that differs from the one in the image. Landed as 47bf89fd after two reviews.
<!-- SECTION:FINAL_SUMMARY:END -->
