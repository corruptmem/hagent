---
id: TASK-230
title: >-
  Skill installer: find skills in the library and in public GitHub repositories,
  and install them
status: Done
assignee:
  - '@claude'
created_date: '2026-12-10 02:50'
updated_date: '2026-12-11 14:22'
labels:
  - app
  - frontend
dependencies: []
ordinal: 310000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design adds a skill finder: search the hagent skill library and public GitHub skill repositories, or paste a GitHub URL, then Install. An installed skill has a name, a source badge, a description, and an 'On for new agents' switch for each agent type. The app fetches a skill once, stores it, and never runs it on the host. Code › Skills in Settings, the machine /skills panel and the New machine agent page use it. The design is the board 'Settings – Code › Skills' of the dark-mode design canvas (the operator's design artefact). The lead gives the builder a copy of the board.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Search returns skills of the library and of public GitHub repositories; a pasted GitHub URL finds the skill in it (test with a fake GitHub)
- [x] #2 Install stores the skill files in the app with a size cap; nothing in the skill runs on the host (test)
- [x] #3 Settings › Code › Skills shows the finder above the installed skills, with the 'On for new agents' switch
- [x] #4 docs/api.md lists the new routes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add a GitHub client (skills/github.py): fixed hosts, also after a redirect; the user agent hagent; no token; byte limits; a cache; a stop until the reset time when GitHub gives a rate limit.
2. Add the kind github to POST api/skills/import. A dry run gives the commit, the files with sizes, the text of SKILL.md and a SHA-256. An install needs the commit and the SHA-256 of the preview. The row goes into the table skills with the source git and the commit as pin. No second store and no migration.
3. Add GET api/skills/find: the shipped skills, the installed skills and GitHub. A GitHub limit gives a notice, not an error.
4. An update of a GitHub skill has the same preview.
5. Code agents can select an installed skill by name in library_skills and in library_skills_default. A turn loads it with the authority none, so its text reaches the model only as tool output.
6. A name of a shipped skill or an app skill is refused. A removal of a skill that an agent or a default names is refused with the names.
7. Build the shared component SkillFinder with a preview dialog. Put it above the installed skills in Settings, Code, Skills. Say that the switch does not change the agents that exist.
8. Tests with a fake GitHub: limits, paths, links, SSRF, rate limit, cache, operator-only routes. Screenshots at 1440 and 390 px.
9. Update docs/design.md, docs/design-code-first.md, docs/api.md, an ADR, frontend/README.md and changes/TASK-230.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built on the branch skill-installer. The task stays In Progress until the lead merges it.
- A GitHub skill is a row of the shared library with the source kind git and the commit as pin. No second store and no migration.
- The app reads the file list of the commit and then each file. It uses no archive and no Git process for GitHub.
- An install needs the commit and the hash of the preview. An update works in the same way.
- A code agent selects an installed skill by name. Only the operator installs. A skill that the operator did not write reaches the model as tool output only.
- One name is one skill. A delete of a skill in use fails with skill_in_use.
- The touched app tests, the structure tests, strict mypy, ruff and npm run check pass. The full app suite did not run.
- The board shows library skills with an Install button. The app has no data for this: each library skill ships with the app.

Fix round after the independent review. The branch has main.
- No text of a stranger gives HTTP 500. A front matter has at most 20 levels: deep brackets kept the YAML parser busy for 4 seconds.
- A slow or a broken repository costs only its own skills. A preview has 45 seconds in total.
- An import of the kind git keeps the Git command for its updates. The note of the first version holds the kind.
- The stored ref is a label. The stored commit is the fact.
- An agent can copy an installed skill into its private skills. The design and the decision record name this limit.

2026-12-11 lead: one independent security review: no blocker, 4 important and 14 minor findings. One fix round (c8310b37, 84222fd5) fixed them. Decision on M8: a private skill can hold any text, also a copy of an installed skill; the decision record says this.

Live test on the VM with the real GitHub: 6 results for 'pdf' in 2 s, the URL of the Raw button finds its skill, and the preview shows the commit, the size and the files. No skill was installed there.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Settings, Code, Skills has a finder for the skills of the library and of public GitHub repositories. The operator reads the text of a skill before the install, and the app installs the commit of the preview. One independent security review and one fix round. Full check PASS (b026f6c9). Released on the VM on 2026-12-11.
<!-- SECTION:FINAL_SUMMARY:END -->
