---
id: TASK-109
title: Agent-owned definition guarded by a tool call judge instead of read-only files
status: Done
assignee:
  - '@builder-109'
created_date: '2026-12-02 01:13'
updated_date: '2026-12-02 10:54'
labels: []
dependencies:
  - TASK-100
priority: high
type: feature
ordinal: 152000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. (1) Merge core.toml into agent.toml: one agent-owned definition file (scope, models, schedules, budgets of the agent, everything that was in core.toml). (2) Merge OPERATOR.md into AGENTS.md as a marked operator section. (3) Remove the read-only protection of env/ and .hagent/ (and of the merged files); instead every change to a guarded path goes to a ToolCallJudge (pydantic-ai-harness) with the operator's default questions: do not edit the operator section of AGENTS.md; only the verifier closes the goal (.hagent/goal.json); do not weaken the judge. (4) The judge configuration lives in a [judge] table of agent.toml (guarded paths and tools, questions, model, on_uncertain); by default it guards itself. (5) Shell commands and code can change files without a judged tool call, so after each command and at each commit the app diffs the guarded paths deterministically and sends each change to the judge; a rejected change is reverted and recorded. (6) Installation settings stay operator-only and are the hard backstop: installation daily budget, approvers, sandbox limits, and a new installation-level allowed-models list (provider/model, wildcards allowed, no price limits; an agent's own model list can only narrow it). (7) Every change to guarded paths is recorded with the judge verdict and shown to the operator. Supersedes: TASK-87 AC3 (read-only binds), the protected-file rules of design-code-first, parts of TASK-82.2 and the deterministic goal.json protection of TASK-100. The sandbox boundary (separate UID, seccomp, resource limits) stays deterministic.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An ADR in docs/decisions records the decision, what it supersedes, and the backstops that stay deterministic (sandbox boundary, installation settings)
- [x] #2 core.toml is merged into agent.toml and OPERATOR.md into a marked operator section of AGENTS.md, with a migration for existing agents (live agents keep their definition and instructions); the requests/core.toml flow is removed or reduced to what is still needed
- [x] #3 env/, .hagent/, agent.toml and AGENTS.md are writable by the agent; ToolCallJudge guards each judged tool call on the guarded paths with the default questions; the [judge] table configures it and the default guards [judge] itself
- [x] #4 After each command and at each commit, a deterministic diff of the guarded paths goes to the judge; a rejected change is reverted and recorded; a test changes agent.toml from a shell script and sees the revert
- [x] #5 Each guarded change is recorded with the verdict and shown in the UI
- [x] #6 Docs (design-code-first, api.md, AGENTS.md safety rule), help text and a changes/ fragment
- [x] #7 An installation-level allowed-models list exists in installation settings: provider/model entries with no price limits (the installation budget covers cost), and wildcards allowed (for example openai/* or anthropic/claude-*); agent model lists only narrow it; installation budget and approvers stay operator-only
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. ADR in docs/decisions (ASD-STE100); installation setting allowed_models (provider/model fnmatch wildcards, unset = all), enforced at definition check and at chat/decision model build for agent calls; installation budget, approvals, sandbox_limits and allowed_models become person-only settings.
2. Merge core.toml into agent.toml (former core under its own table, no key clashes) and OPERATOR.md into a marked operator section of AGENTS.md; migration of live agents (byte-exact operator text, to_data round trip); goal distillation reads the section text; requests/core.toml intake removed, operator request kind kept for goal escalation.
3. Judge core (path + unified diff + questions) used by a ToolCallJudge subclass on file tools and by the diff-then-judge check after each command and at each commit; accepted snapshot outside the tree; reject = revert + record; [judge] table in agent.toml, guards itself by default; meter purpose for judge calls.
4. Preamble: minimal edits to protected-file, requests and [goal] text only (lead: no TASK-82.3 fold; TASK-114 rewrites the prompt).
5. UI for guarded changes with verdicts; docs; changes/TASK-109.md.
Open question before phase 2: definition fields that widen reach (mode live/shadow, tools.manage, peers, knowledge attachments) once agent-owned.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator correction 2026-12-02: the installation-level allowed-models list has no price limits (the installation daily budget covers cost). It is a plain list of provider/model entries; an agent's own model list can only narrow it.

Operator addition 2026-12-02: the installation allowed-models list supports wildcards.

Lead note 2026-12-02: hagent never lowers workspace authority, so skills in an agent's own .agents/skills/ are listed in the catalogue with operator authority (verified with a probe). Under TASK-109, guard .agents/skills/ with the judge too, or wrap the repo in an AuthorityWorkspace with .agents/skills/ below operator so the harness offers those skills through list_skills instead of the instructions.

Phase 1 done (commit on task-109): ADR docs/decisions/2026-12-02-guard-the-agent-definition-with-a-tool-call-judge.md; installation setting allowed_models (providers/allowed_models.py; fnmatch on provider/model, unset = each model) checked by DefinitionChecker at each save and by ProvidersComponent.check_allowed at each chat and decision model call charged to an agent; OPERATOR_ONLY_SETTINGS (installation_daily_budget_usd, approvals, sandbox_limits, allowed_models) refused for agent actors in SettingsService and manage.change_settings (operator_only_setting); Settings UI field. Pre-existing failure not from this branch: test_tool_names_fixture (TASK-100 goal tools missing from frontend tool-names.json). Phase 2 blocked on operator questions in the ADR: reach fields (mode, tools.manage, peers, knowledge) in [core], and .hagent/ staying app-owned.

Phase 1 fix: ModelNotAllowedError derives from ProviderError (turn, rule and decision paths catch it). An installation refusal_fallback_model out of allowed_models counts as off (SettingsComponent.refusal_fallback_model), so a narrowed list does not stop each code turn; the definition models (chat, summary, own fallback, guardrails.models) are checked at save. ADR decision 5 reworded: .hagent/ stays root-owned with its read-only bind; the goal.json refusal becomes a judged, app-executed write. Open questions rephrased as confirmations with defaults.

Phase 2 (41db51f): core = [core] table of agent.toml between marker lines; operator section of AGENTS.md between markers, byte-exact. DB stays source of truth in phase 2: the sync writes both parts back (event rendered_part_restored); phase 3 swaps this for the accepted snapshot + judge. Sync migrates core.toml/OPERATOR.md away. Operator readers go through RepoService.operator_instructions (falls back to the definition text). requests/OPERATOR.md intake removed; goal escalation via goal.escalate(goal, reason), goal panel 'needs operator' + Resume goal (POST conversation/goal/resume, event goal_resumed). Lead limits decision: model_calls 1000, tool_calls 100000, budget.max_tool_calls 10000, fix_attempts 50, runs_per_turn ceiling 1000, wider ranges; migration 20261202074107 lifts old defaults.

Phase 3a (3442309): code/guard.py (judge core, [judge] table, flags, GuardJudge ToolCallJudge on {path, diff}), repos/accepted.py (accepted snapshot in the git dir), code/guard_service.py (diff check, records in code_guarded_changes), GET api/agents/{id}/code/guarded.
Phase 3b (abea3c1): PROTECTED_PATHS empty (env/ writable; brain stays read-only); app writes update the snapshot under the repo lock; re-compare under the lock before accept/revert; restore removes entries in the way; deterministic checks before file tools; GuardApplier (core/operator section -> definition version, dependencies -> apply_requirements, app writes uv.lock); goal.json write by the app after the judges; check before code__test_invoke and in CodeRuntime.reload, after remove_path; requests/core.toml intake gone, migration closes pending core/operator requests.
Phase 4 (aa6563b): minimal preamble edits (layout lines, Guarded files paragraph, conflict rule, goal rule, git__commit line, set_goal text).
Phase 5 (b9de0e8): Requests tab lists guarded changes (reach first); ADR, design-code-first note, api.md, changes/TASK-109.md.
Merge impl2 (2df3343): TASK-118 escalate renamed note_blocker; escalate stays the TASK-109 helper.

Review fixes (ac8575b): the apply re-reads the live agent and the hooks refresh it (two cores in one turn = two versions); the parser ignores [judge]; the reach flag reads the rendered core (tool group booleans, HA level/scope/services, store access, removed approvals); a cut diff and a full scan fail closed; a test runs the production judge_model outside a turn. Open for the lead: the goal.json write skips gate.call (no executor audit row); the core/operator approval code paths are dead and their tests were removed; the prompt keeps the '# OPERATOR.md' header and source label (TASK-114).

Lead decision (cafce86): report_blocked escalates the goal at once with the blocker reason; note_blocker removed. In a distil turn the escalated placeholder keeps the current hash and asks for a distil at the resume. The resume clears the blocker.

Review fixes (aad1359..b45a396): B1 tool paths normalised as the tree workspace does; B2 commit, run and test copies, AGENTS.md and private skills read the accepted view, a change during the judge call is reverted and recorded, a failed check blocks the commit, test run and reload; S1 diff prompt through the harness tool_call_prompt; S2 judge model from the operator-only setting guard_judge_model, a build failure rejects each change; S3 reach flag on the parsed core with more fields; S4 operator_sha on each record and an 'operator section changed' marker; S6 backup table and revert file for the runaway-limits migration.

Lead decisions (eb22ceb, f89d377): the operator-section marker follows only an accepted operator_section flag; the default guarded paths and questions are a floor that [judge] adds to; one diff check makes at most MAX_JUDGE_CALLS_PER_CHECK (2000) judge calls, then rejects the rest; the ADR states that an applied version has change edit and no actor, and the guarded-change record names it. Merged impl2 (3e2ff62): no conflicts; client modules and wheel hash unchanged.

Re-review fixes (28abf1c): F1 the revert file lowers each limit above the old bound in every row; F2 output_keys/output_platforms are allowlists (a new entry in a non-empty list or an emptied list is wider reach). Merged impl2 TASK-127 (3122749): resumed_at and decided both end an escalation via GoalState.resume(why).

Full check fixes (535b1cd, d2be782): the sandbox limit tests set runs_per_turn; option A: AcceptedDefinitionWriter (agent id + change kind, bytes from the accepted record) replaces CodeComponent.agents and is the third allowed path in test_tools_no_writer.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
core.toml merged into an agent-owned [core] table of agent.toml and OPERATOR.md into a marked operator section of AGENTS.md; read-only protection replaced by a ToolCallJudge plus a diff-then-judge check after each command and at each commit, with revert on reject; a floor of default guarded paths and questions; judge model is the operator-only guard_judge_model; fail closed on every error and a per-check call limit; the accepted snapshot feeds commit, reload, tests, instructions and skills; a narrow AcceptedDefinitionWriter is the only writer tools can reach; installation allowed models with wildcards; escalate() helper; runaway-only limits with a revertible migration. Two independent reviews (2 blocking + 6 should-fix, then 2 should-fix) all fixed. Full check 4415 + 535 passed. Released in 0.5.25.
<!-- SECTION:FINAL_SUMMARY:END -->
