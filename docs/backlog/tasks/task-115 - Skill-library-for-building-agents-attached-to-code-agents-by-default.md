---
id: TASK-115
title: 'Skill library for building agents, attached to code agents by default'
status: Done
assignee:
  - '@builder-115b'
created_date: '2026-12-02 02:05'
updated_date: '2026-12-02 13:32'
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
- [x] #1 Library skills are served read-only to code agents through the harness Skills capability; an agent cannot change them from tools, shell or code
- [x] #2 Per-agent selection of library skills and an installation default set for new agents; the live agents get the default set by migration; the UI shows which skills an agent has (read-only except the selection)
- [x] #3 The initial library skills exist, each with source, licence and attribution for adapted ones, and none names a hagent tool
- [x] #4 A test proves an attached library skill appears in the turn's catalogue and a detached one does not
- [x] #5 Docs, an ADR note if the design changes, and a changes/ fragment; TASK-66.12 closed or updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Phase 2 (builder 115b):
1. Definition field library_skills (in [core], so the TASK-109 judge guards each change; code agents only; unique names; the outside check refuses a name that the library does not have). null at create: the installation default.
2. skills-library/ ships with the app (Dockerfile, package-app.sh); code/skills_library.py lists it. turn_skills adds a third Skills source (include=selection, unknown_names=skip) after the private and app skills; both turn and compaction pass the selection.
3. Installation setting library_skills_default (operator only); unset = the built-in default (all nine skills). AgentService.create fills it for a new code agent.
4. Migration sets the default set on the current definition version of each code agent, with a revert file.
5. GET /api/library-skills; Definition tab panel with a checkbox per skill and Save; Settings control for the default set.
6. Tests: catalogue attached vs detached (AC #4), read-only, create default, migration, setting; docs (design 15, ADR note, api.md, README), changes/TASK-115.md, TASK-66.12 update.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Phase 1 (builder, 2026-12-02): wrote the library skills as files in skills-library/<name>/SKILL.md, with skills-library/README.md (source, upstream commit, licence, attribution for each skill) and skills-library/licenses/ (full MIT texts). Adapted (MIT): karpathy-guidelines (forrestchang/andrej-karpathy-skills @2c60614; MIT stated in README and frontmatter, no LICENSE file, no copyright line), systematic-debugging, verification-before-completion, writing-plans (reframed as goal -> milestones over turns), test-driven-development (obra/superpowers @22f0b46, (c) 2025 Jesse Vincent). Own, ASD-STE100: commit-messages, agent-notes, validating-against-independent-evidence, choosing-a-model. Adaptations drop human-partner, handoff, superpowers cross-refs and the secrets-echo example. Each SKILL.md is under 4 kB. app/tests/test_skills_library.py: loads the library with Skills + ArtifactScanner (nothing skipped, no advice), names match folders, descriptions present, README lists each skill, no hagent tool name (CODE_TOOL_NAMES, TURN_TOOL_NAMES, dotted and underscore) or hagent file name in any SKILL.md, licence files exist. Red check: a skill with an HTML comment is skipped as flagged. Not done (waits for TASK-109): serving, per-agent selection, default set, migration, UI, AC #1/#2/#4.

Correction: the licence notices moved from skills-library/licenses/ to a LICENSE.txt in each adapted skill folder (license: field points to it), so the notice travels with the skill on export. The karpathy repo now redirects to multica-ai/andrej-karpathy-skills.

Phase 2 (builder 115b, 2026-12-02):
- Selection: definition field library_skills (tuple of skill names | null, max 50, code only, no duplicates). It is in [core] of agent.toml, so the TASK-109 judge checks each agent change; the outside check (DefinitionChecker) refuses an unknown name with unknown_library_skill before any judge call. null at create: AgentService.create fills the setting library_skills_default.
- Setting library_skills_default (operator only, SETTING_NAMES, settings API defaults, Settings UI). Unset: DEFAULT_LIBRARY_SKILLS (all nine).
- Serving: hagent_app/skills_library.py (LIBRARY = repo/skills-library; top level of the package to avoid an import cycle). turn_skills(accepted, library=...) adds a third harness Skills source (include=selection, unknown_names=skip, keep_first) after private and app skills; the turn and the cache-expiry compaction pass the selection. Dockerfile and scripts/package-app.sh copy skills-library/.
- Migration 20261202120832_library_skills sets the default set on the current version of each live code agent with no selection (in place, as the runaway migration); revert file removes the field and the setting. test_migration_library_skills keeps the SQL list equal to DEFAULT_LIBRARY_SKILLS.
- Route GET api/agents/library-skills (name, description, license). UI: Library skills panel on the Definition tab of a code agent (checkbox + description, Save/Discard, version conflict keeps the draft); Settings control for the default set.
- Tests: test_library_skills.py (create default, operator change, unknown name, bad setting, pipeline refusal, route, read-only loader), test_code_conversation AC #4 turn catalogue (attached in, detached out, private wins), test_code_guard (judged [core] selection change accept/reject, unknown name no judge call, migrated selection rendered with no restore event and no judge call), frontend DefinitionView and Settings tests.
- Docs: design-code-first 15 as-built, ADR 2026-12-02-ship-the-skill-library-with-the-app, api.md, app/README revert note, skills-library/README, changes/TASK-115.md.
- Not run: full check. test_code_cli sandbox tests fail locally because the disk is full (1015 MiB free, the sandbox needs 1024); not related to this change.

Review fixes (builder 115b): a reset of a code agent now applies the default set, as a create does (AgentService._with_library in reset and reset_target); api.md says a restore of a version from before the migration gives null, and that an older definition saves with no new version (update_agent compares the parsed to_json). skills-library/README: removing or renaming a skill needs a migration of library_skills. New test: the default set loads beside the app skills with nothing skipped and nothing in the run workspace.
AC evidence: #1 test_library_skills_load_read_only_from_the_app_folder, test_the_default_set_loads_cleanly_beside_the_app_skills, test_a_library_skill_selection_is_a_judged_core_change; #2 test_a_new_code_agent_gets_the_installation_default_set, test_a_reset_code_agent_gets_the_default_set, test_the_operator_changes_the_selection, test_live_code_agents_get_the_default_set, test_a_migrated_selection_is_rendered_as_an_app_write, vitest DefinitionView 'shows the library skills and saves only the selection'; #3 test_skills_library.py (phase 1) plus the serving test; #4 test_an_attached_library_skill_is_in_the_catalogue; #5 design 15 as-built, ADR, api.md, changes/TASK-115.md, TASK-66.12 notes.
Validation: touched pytest files (about 1,100 tests) pass; vitest 537 pass; tsc, eslint, prettier, ruff, mypy strict pass. Full check not run. Status stays In Progress for the lead.

Review round 1 (lead decisions): (1) the deterministic guard check refuses a private skill with a library or app skill name (folder or frontmatter name, NFKC + casefold; removal allowed; no judge call; reverted), plus a default judge question on removing a name from core.library_skills; (2) _with_library leaves out default-set names the library lacks, with a warning; README rule covers the stored setting; (3) Dockerfile asserts check_library(); AgentsComponent.start logs an error when the default set is missing; (4) migration name in the comment fixed. Tests: test_a_private_skill_cannot_take_a_library_or_app_name (3 cases), test_the_judge_asks_about_a_dropped_library_skill, test_a_removal_of_a_shadowing_skill_is_not_refused, test_a_stored_default_with_a_removed_skill_still_creates, test_a_missing_library_logs_an_error. Merged impl2 (TASK-86, then e593d18); ADR index conflict resolved by keeping both lines. Touched tests: 691 passed after the merges (test_code_cli passes now that the disk has space); npm run check passes (541 vitest); mypy strict passes.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Shared skill library (skills-library/, adapted Superpowers and Karpathy skills with attribution) shipped with the app and served read-only through the harness Skills capability; per-agent selection core.library_skills is a judged change; operator-only installation default set; live agents get the default set by migration; a private skill cannot take a library or app skill name; a default judge question for a dropped library skill; image build asserts the default set; revertible migration. Review: approve with 4 should-fix, all fixed. Full check 4501 + 543 passed. Released in 0.5.27. TASK-66.12 stays open for exporting the old pipeline shared skills.
<!-- SECTION:FINAL_SUMMARY:END -->
