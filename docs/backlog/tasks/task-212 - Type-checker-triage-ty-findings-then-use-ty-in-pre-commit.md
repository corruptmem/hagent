---
id: TASK-212
title: 'Type checker: triage ty findings, then use ty in pre-commit'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-09 02:11'
updated_date: '2026-12-09 22:39'
labels:
  - tooling
dependencies: []
priority: medium
ordinal: 271000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Measured 2026-12-09 on the app (550 files): mypy strict 35 s and 1.08 GB cold (new worktree), 1.9 s warm (incremental cache); ty 1.3.0 3.7 s and 0.34 GB with no cache. ty reports 75 diagnostics that mypy does not: 30 deprecated warnings and 45 errors (15 invalid-argument-type, 6 unsupported-operator, 5 no-matching-overload, 5 invalid-type-form, 5 incompatible-method-override, others). Triage them: fix real bugs, configure or suppress false positives with a reason. Then run ty in the pre-commit hook (fast for every builder commit) and keep strict mypy in mise run check (once per merge) until ty covers what the mypy configuration checks (pydantic plugin, strict flags). Decide later whether mypy can go.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each ty diagnostic is fixed or suppressed with a reason; ty check passes on app/src
- [x] #2 The pre-commit hook runs ty; mise run check still runs strict mypy
- [x] #3 A short note in docs (tooling) records the measurements and the reason for the split
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Run mise run setup. Pin ty (uvx ty@1.3.0 or the current version) and record it.
2. Triage each diagnostic on app/src: fix real bugs (test when behaviour changes); suppress false positives with a reason, configuration in pyproject first, inline only with a reason.
3. Add ty to pre-commit through scripts/heavy with the typecheck class. Keep strict mypy in mise run check.
4. Write a short tooling note with the measurements and the reason for the split.
5. Run the touched tests, ruff and mypy, then the full app suite once through the slot script.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
ty 1.3.0 on app/src (2026-12-09): 82 diagnostics, 50 errors and 32 deprecated warnings.
Fixed (11 sites): BudgetReader.budget_state agent_id positional-only (ProvidersComponent did not match the protocol by parameter name; callers pass it positionally); builtins.list in the annotations of GuardrailsComponent and ShadowLog (their method list shadows the builtin in class-scope annotations under 3.14); worker StreamReader bound before the lambda; transcript cache narrowed; output_format returns the allowed element; outline kind map typed; runtime limit error string in a variable; AG-UI args and catalogue area sort key through str(); knowledge folder dict annotated; Skills[None].combine; reasoning casts. Four mypy ignores went away.
Suppressed inline with a reason line (# ty: ...) and # ty: ignore[rule] (24 lines): upstream overrides (descriptor, get_toolset, read-only workspace backend, Jinja concat), Jinja globals/tests update, aiohttp attrs ClientWSTimeout, plain-dict ModelSettings/profile, the CodeCalls captures, _QueueWriter, writer/scheduler item kinds, dataclass fields, configured thinking effort, aware-time subtractions (waker invariant; durations catches TypeError), resume turn_id.
deprecated off in [tool.ty.rules]: 16 RetryPromptPart (Pydantic AI v3 removal, behaviour change) and 16 Iterator/AsyncIterator context-manager returns, left for a follow-up to keep the diff small while other branches are open.
Hook: ty replaces mypy in pre-commit (scripts/heavy, typecheck class, uvx ty@1.3.0 --error-on-warning). Scope app/src and client/src (client clean). app/tests has 354 ty diagnostics: not in scope.
Measured: mypy cold 68.5 s 1.41 GB (nice 19 under lock), warm 2.5 s 0.21 GB, 647 files; ty 1.0-2.9 s 0.37 GB. Note in docs/tooling.md.

Validation: uvx ty@1.3.0 check --error-on-warning: All checks passed (app/src, client/src). pre-commit run ty: Passed. mypy strict (647 files): no issues. ruff check and format: clean. Full app suite (pytest-slot b212): 5688 passed, 29 skipped, 1 failed. The failure is test_a_default_agent_with_an_open_goal_renders_within_the_bound (instructions 17057 > 17000). It fails the same way on the branch base ded5ef8b and passes on main 300dd66f, so it does not come from this branch.

Merge check: git merge-tree main(300dd66f) HEAD has no conflicts. ty on the merge result finds 6 invalid-argument-type errors at code/step_log.py:185 (a file main added after the base; ty does not narrow through all()). Fix or suppress that line in the merge, or the new hook fails each commit.

2026-12-09: merged into main (d918b39d). The lead fixed the step_log index check with a _count helper (ty and mypy agree, no ignore). Full check passed: 5726 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Triaged 82 ty 1.3.0 diagnostics on app/src: fixed 11 sites (one real protocol mismatch, BudgetReader.budget_state; the class-scope list shadowing in two classes), suppressed 24 lines with a reason, turned off deprecated until a follow-up. ty replaces mypy in the pre-commit hook; strict mypy stays in mise run check. docs/tooling.md records the measurements and the reason. Verified with ty, mypy, ruff, pre-commit and the full app suite (one failure that predates the branch).
<!-- SECTION:FINAL_SUMMARY:END -->
