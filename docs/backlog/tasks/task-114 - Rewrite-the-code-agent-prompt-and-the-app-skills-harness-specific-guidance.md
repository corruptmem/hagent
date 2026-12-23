---
id: TASK-114
title: Rewrite the code agent prompt and the app skills (harness-specific guidance)
status: Done
assignee:
  - '@builder'
created_date: '2026-12-02 02:05'
updated_date: '2026-12-02 13:50'
labels: []
dependencies:
  - TASK-109
priority: high
type: feature
ordinal: 157000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision 2026-12-02. Split agent guidance by one test: would it need to change if hagent changed? Harness-specific guidance lives in the app (prompt core and app skills in app/src/hagent_app/code/skills/), updated with each release and never copied into agents. Rewrite the turn prompt: a short fixed core (identity, the code contract, trust frames and safety rules, the layout after TASK-109), with how-to detail moved into app skills. App skills: hagent-cli and model-calls (revise), plus new skills for goals and the verifier (set_goal, claims, waits, escalation), where things go in hagent (memory tool vs knowledge/ vs conversation search vs git vs AGENTS.md, and what each is for), outputs/required outputs/shadow mode and going live, and agent.toml/requests/the judge. Use the catalogue's own term consistently (the harness lists skills as deferred capabilities loaded with load_capability). Make the essential testing workflow hard to miss (Occupancy never used hagent invoke in 147 turns). Override Planning's 'call it first for multi-step work' so the plan holds goal milestones. Fold TASK-82.3 here.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The core prompt is at most about half the current 5.9k characters and holds no how-to detail that a skill covers; each statement in it is still true after TASK-109 and TASK-100
- [x] #2 App skills cover: hagent CLI, model calls, goals and the verifier, where things go (memory, knowledge/, history search, git, AGENTS.md), outputs and shadow mode, agent.toml/requests/judge; each has a precise description for the catalogue
- [x] #3 Terminology matches the harness catalogue; the prompt tells the agent to load the testing skill before it changes the entry function
- [x] #4 A test renders a full turn's instructions and checks size bounds and that every app skill is listed
- [x] #5 Docs (design-code-first prompt and skills sections) and a changes/ fragment; TASK-82.3 closed as folded in
- [x] #6 The prompt and app skills set a decisive default for shadow mode, and RefineOutput, the goal text and the judge focus are reviewed for caution bias with the decision recorded
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Cut the preamble (conversation._PREAMBLE) to about 3k characters: identity, contract, short layout, trust frames and safety rules, decisive defaults (shadow is the test environment; act, test, commit; operator__ask once). Drop tool how-to that the tool schemas or a skill cover. Name the testing skill before entry-function changes.
2. Rename the operator frame heading and source from OPERATOR.md to the operator section of AGENTS.md.
3. App skills (hagent- prefix so a private skill does not hide them): revise hagent-cli and model-calls; add hagent-testing, hagent-goals, hagent-repository (where things go), hagent-outputs-and-shadow, hagent-definition (agent.toml, [core], judge, requests/packages.toml, operator.ask). Build-only advice stays in skills-library (choosing-a-model already covers when a model call is worth it).
4. Caution-bias review (AC 6): Goal(headless=False) so the harness text 'nobody is available ... claim success without evidence' goes; RefineOutput with own instructions (fix real errors only, no added caveats); judge_focus steers against stalling and hedging; Planning guidance that puts goal milestones in the plan. Shorten GOAL_FRAME where the goals skill covers the detail.
5. Tests: update pinned strings; new test renders a full turn's instructions, checks size bounds and that each app skill folder is in the catalogue.
6. Docs: design-code-first 11.2, 15, 19.1; changes/TASK-114.md. TASK-82.3 superseded and folded in.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-02: the code agents are too conservative overall. The rewrite must push towards delivery: shadow mode is the safe test environment, so in shadow be decisive and ship working improvements; prefer a working change plus a test over documenting limitations; state limits once, briefly, in knowledge/, not in AGENTS.md or every reply; no hedging boilerplate in final answers. Review the always-on capabilities that add caution or extra passes: RefineOutput (a second self-review request after every final answer; it mostly restates the same answer with more hedges), the Goal harness text ('Do not ... claim success without evidence'), TrajectoryJudge focus. Measure turn length and output before and after on recorded turns if possible.

Caution-bias review (AC 6), decisions:
- Goal harness text: Goal(headless=False). The headless text said 'nobody is available to answer' (false since operator.ask) and 'do not ... claim success without evidence' (the verifier already checks each claim). The preamble keeps the safety part: no invented credentials, no way around a scope check, an approval or the judge.
- RefineOutput: stays on by default (a flag default change would touch stored definitions). Own instructions REFINE_INSTRUCTIONS: fix wrong facts and missing parts only, add no caveats, hedges or limits, give the answer again revised or unchanged.
- TrajectoryJudge: DELIVERY_FOCUS in every turn (before: no focus without a goal). It steers against documenting a limit instead of fixing it, hedges, questions the agent can answer itself, and treating shadow mode as unsafe; it never steers towards more caution. With an open goal the focus also holds the goal.
- Planning: own PLANNING_GUIDANCE replaces 'for multi-step work, call it first'; the plan holds the goal milestones.
- GOAL_FRAME: shorter; the tool rules and the turn-end states are in hagent-goals. WAYS_OUT unchanged.
Preamble: 2903 chars (2963 with an open goal), from 6789/6966 on impl2. App skills hagent-testing, hagent-goals, hagent-repository, hagent-outputs-and-shadow, hagent-definition (new, hagent- prefix so the shadowed-name rule and keep_first protect them); hagent-cli and model-calls revised (no OPERATOR.md/core.toml; the obsolete 'approve the new environment lock' text replaced by the client_updated path). Operator frame heading '# Operator instructions', source 'AGENTS.md operator section'.
Not done: no before/after measure on recorded turns; the build has no access to the live system. Compare turn length and output on the live system after the release.
Tests: test_code_capabilities, test_code_cli, test_code_files, test_skills_library, test_code_conversation, test_code_turn_tools, test_code_goal (417 passed), plus test_code_guard, compaction, requests, operator_requests, package_requests (194 passed). mypy clean on the touched files.

Review round: the judge delivery focus keeps steering a live agent that commits an untested change; GOAL_FRAME names the four turn-end states again; the full-turn test bounds the rendered instructions (about 6k chars in the rig, bound 8k); 'do not repeat an open question' stays in OPEN_REQUESTS_HEAD of each prompt with an open request. Obsolete-term sweep over app/src and client/src: no model-facing OPERATOR.md, core.toml or report_blocked text remains; the docstrings of the legacy migration code (render.py, parse.py, runtree.py, repo_workspace.py, change_requests/service.py) stay. Touched tests plus test_changelog: 427 passed.

Lead decision: RefineOutput is off by default for new code agents (Capabilities.refine_output = False). Stored definitions hold every flag, so existing agents keep their explicit value (test). REFINE_INSTRUCTIONS stays for agents that turn it on. Docs (api.md, design 11.2 and 19.1), help text and the frontend fixture updated. Merged impl2 (0.5.27) with no conflict. The compaction tests now turn every flag on explicitly. Touched tests: 520 + 71 passed after the merge; vitest passed.

Review fixes (S1-S6): judge_focus(goal, mode) states the mode; SHADOW_FOCUS keeps the delivery push, LIVE_FOCUS (also for an unknown mode) keeps the judge's caution and steers on commits without a test and hagent invoke run and on unneeded real writes; a test for each mode. Preamble: one live-mode sentence (a commit acts on the home: hagent invoke first, --live only for a needed HA write); 3031/3091 chars, bound 3100. hagent-testing: live-mode section; shadow claims softened to 'writes do not reach HA'. hagent-definition lists all six default judge questions (with the library_skills question). hagent-outputs-and-shadow description names the error wake reason from the source stale_outputs. New test renders a default-Capabilities agent with an open goal: goal frame and planning guidance present, about 14.4k chars, bound 17k. Operator-frame rule says 'directly under the next heading' again. Touched tests: 422 + 140 passed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Core prompt cut from 6,789 to about 3,030 characters (identity, contract, layout, judge, trust frames, safety rules, decisive defaults, one live-mode sentence); harness guidance moved into app skills (hagent-testing, hagent-goals, hagent-repository, hagent-outputs-and-shadow, hagent-definition, revised hagent-cli and model-calls); build advice stays in the library; obsolete OPERATOR.md, core.toml and report_blocked text removed. Caution-bias review: goal headless=False, mode-aware trajectory judge focus (delivery push in shadow only), RefineOutput off by default for new agents with tighter instructions. Full-turn tests bound the instructions. Review: approve with 6 should-fix, all fixed. Full check 4509 + 543 passed. Released in 0.5.28.
<!-- SECTION:FINAL_SUMMARY:END -->
