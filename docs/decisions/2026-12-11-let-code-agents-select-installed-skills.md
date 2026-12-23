# Let code agents select installed skills

## Context and Problem Statement

The decision record
[Ship the skill library with the app](2026-12-02-ship-the-skill-library-with-the-app.md)
gives a code agent only the skills of a release. The operator also wants
skills from public GitHub repositories (TASK-230). The app already has a
store for skills of the operator, the **shared library**, but only pipeline
agents and machine agents use it.

A skill from a public repository is text that nobody checked. An agent can
control a home, so the text must not get the authority of the operator.

## Decision

1. The app installs a skill from GitHub into the shared library. There is
   one store for all agent types.
2. A code agent selects a shared skill by name in `library_skills`, the
   field that selects the skills of the skill library. One name is one
   skill: a shared skill cannot take the name of a skill that the app ships.
3. A shared skill that the operator did not write has no operator authority.
   The app gives it to the model as the output of a tool, not in the
   instructions.
4. The app keeps the commit of the install. Only the operator installs,
   updates and deletes. The operator sees the content first.
5. The app refuses to delete a skill that an agent or a default names.

Tradeoffs:

- A code agent with an installed skill has three more tools and some lines
  of prompt. An agent without one has no change.
- The operator must turn a skill off for each agent before a delete.
- The app does not stop an agent that copies the text of an installed skill
  into a private skill, also under the same name. The private skill then
  wins, and its name and description are in the instructions. An agent can
  write any text in its private skills, so a check of the name gives no
  protection. The operator reads a skill before the install for this reason.
- The search finds only repositories with the topic `agent-skills`. A
  search in the code of GitHub needs an account. A pasted URL finds each
  other public skill.

## Alternatives Considered

- **Copy the skill into the repository of each agent.** The agent could
  change it, and an update would change many repositories.
- **A second store for code agents.** Two stores with two sets of rules for
  one type of object.
- **A clone or an archive of the repository.** It downloads all files of a
  repository for one folder, and it needs a process or an unpack step for
  hostile data.

## More Information

- Backlog: TASK-230. TASK-210.29 uses the finder for machine agents.
- The rules: `docs/design.md` section 13.7, `docs/design-code-first.md`
  section 15.
- The code: `components/hagentd/src/hagent_app/skills/github.py` and
  `components/hagentd/src/hagent_app/skills/workspace.py`.

- 2026-12-18: replaced by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`).
