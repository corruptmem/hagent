---
id: TASK-261.5
title: Remove the agent programs from this repository and the image
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-23 01:36'
updated_date: '2026-12-25 22:01'
labels:
  - machine
  - cleanup
dependencies:
  - TASK-261.2
  - TASK-261.4
parent_task_id: TASK-261
ordinal: 396000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove machine-agent/, client/, the generator of the client library, update-agent.sh, the runner unit, and the app code and documents that serve only them. The machine image keeps systemd, git, uv and python3-venv for templates.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The image holds no agent program and a new machine from the default template works
- [x] #2 docs/design-machine.md describes the channel API as the only contract with an agent
- [x] #3 mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Keep for TASK-264.2: hagent_agent, hagent_machine, their tests and the image build. The default template (ece11d7) has no manifest and no setup script, so a new machine runs the default agent of the image.
2. Remove the runner: hagent_runner, its unit, its parts of the image scripts, its tests.
3. Remove the client library, its generator and the app code that only the library can reach.
4. Remove update-agent.sh. The problem image_outdated stays and names another next step.
5. Update the documents, AGENTS.md, mise.toml and the changelog fragment.
6. Run the touched tests, ruff, mypy and the web checks. Build the image if the computer can do it.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-23: hagent-default-template no longer has hagent_machine. Remove its mentions here too: design-machine.md, OutsideHour.tsx (the text for calls outside a turn), test_machine_incus.py and the image scripts.

2026-12-23: TASK-264 replaces the machine image of this repository with a published image of the agent repository. deploy/machine/image goes with TASK-264.2, not with this task.

2026-12-25: removed hagent_runner, client/, the generator, hagent-runner.service, update-agent.sh and the tools that only the library signatures kept (branch remove-agent-programs, 903b0b24).

Waits for TASK-264.2: hagent_agent, hagent_machine, their tests and deploy/machine/image. The app reads the default template at ece11d7 as no manifest, no setup script and no agent entry. So a new machine runs the default agent of the image. Without it, a new machine has no agent. Criterion 1 is not met before TASK-264.2.

2026-12-25: 478abfe8 also removes the llm.* tools, which only the client library called. The machine image builds without the runner and the client library. Not tested: a real Incus server and the full check. IMAGE_VERSION stays 11.

2026-12-25: TASK-264.2 removed the rest (default agent, hagent_machine, image build). The full check passes on 39544ada. Criterion 1 waits for a real create on the live system with a new release of the template.
<!-- SECTION:NOTES:END -->
