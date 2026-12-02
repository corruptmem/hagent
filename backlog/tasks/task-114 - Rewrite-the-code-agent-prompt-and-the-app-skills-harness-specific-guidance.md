---
id: TASK-114
title: Rewrite the code agent prompt and the app skills (harness-specific guidance)
status: To Do
assignee: []
created_date: '2026-12-02 02:05'
updated_date: '2026-12-02 02:11'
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
- [ ] #1 The core prompt is at most about half the current 5.9k characters and holds no how-to detail that a skill covers; each statement in it is still true after TASK-109 and TASK-100
- [ ] #2 App skills cover: hagent CLI, model calls, goals and the verifier, where things go (memory, knowledge/, history search, git, AGENTS.md), outputs and shadow mode, agent.toml/requests/judge; each has a precise description for the catalogue
- [ ] #3 Terminology matches the harness catalogue; the prompt tells the agent to load the testing skill before it changes the entry function
- [ ] #4 A test renders a full turn's instructions and checks size bounds and that every app skill is listed
- [ ] #5 Docs (design-code-first prompt and skills sections) and a changes/ fragment; TASK-82.3 closed as folded in
- [ ] #6 The prompt and app skills set a decisive default for shadow mode, and RefineOutput, the goal text and the judge focus are reviewed for caution bias with the decision recorded
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator 2026-12-02: the code agents are too conservative overall. The rewrite must push towards delivery: shadow mode is the safe test environment, so in shadow be decisive and ship working improvements; prefer a working change plus a test over documenting limitations; state limits once, briefly, in knowledge/, not in AGENTS.md or every reply; no hedging boilerplate in final answers. Review the always-on capabilities that add caution or extra passes: RefineOutput (a second self-review request after every final answer; it mostly restates the same answer with more hedges), the Goal harness text ('Do not ... claim success without evidence'), TrajectoryJudge focus. Measure turn length and output before and after on recorded turns if possible.
<!-- SECTION:NOTES:END -->
