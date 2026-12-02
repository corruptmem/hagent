# Skill library

This folder holds the **library skills**. A library skill is advice on how
to build and run an agent. The advice stays true if hagent changes. So a
library skill names no hagent tool and no hagent file layout. For the
mechanics of hagent, a library skill points to the **app skills** in
`app/src/hagent_app/code/skills/`.

Each skill is a folder with a `SKILL.md` file in the Agent Skills format
(agentskills.io). The audience is an agent that works alone, in turns,
with no person to pair with.

The app serves the library read-only (TASK-115). Each code agent selects
library skills with the definition field `library_skills`, and a new code
agent gets the installation setting `library_skills_default`. Each turn
loads the selected skills after the private skills and the app skills.
The decision record
`docs/decisions/2026-12-02-ship-the-skill-library-with-the-app.md` gives
the rules. A new skill does not join the selection of an existing agent.

## Skills

| Skill | Source | Licence | Attribution |
|---|---|---|---|
| `karpathy-guidelines` | Adapted from `skills/karpathy-guidelines` of [forrestchang/andrej-karpathy-skills](https://github.com/forrestchang/andrej-karpathy-skills), commit `2c606141936f1eeef17fa3043a72095b4765b9c2` | MIT, `LICENSE.txt` in the skill folder | The contributors of that repository. The source states MIT in its README and its frontmatter, and has no LICENSE file. The repository now redirects to `multica-ai/andrej-karpathy-skills`. |
| `systematic-debugging` | Adapted from `skills/systematic-debugging` of [obra/superpowers](https://github.com/obra/superpowers), commit `22f0b463e7a5e579904dd6211a520321035526f7` | MIT, `LICENSE.txt` in the skill folder | Copyright (c) 2025 Jesse Vincent |
| `verification-before-completion` | Adapted from `skills/verification-before-completion` of obra/superpowers, same commit | MIT, `LICENSE.txt` in the skill folder | Copyright (c) 2025 Jesse Vincent |
| `writing-plans` | Adapted from `skills/writing-plans` of obra/superpowers, same commit. Reframed as a goal broken into milestones that span turns. | MIT, `LICENSE.txt` in the skill folder | Copyright (c) 2025 Jesse Vincent |
| `test-driven-development` | Adapted from `skills/test-driven-development` of obra/superpowers, same commit | MIT, `LICENSE.txt` in the skill folder | Copyright (c) 2025 Jesse Vincent |
| `commit-messages` | hagent | Licence of this repository | hagent |
| `agent-notes` | hagent | Licence of this repository | hagent |
| `validating-against-independent-evidence` | hagent | Licence of this repository | hagent |
| `choosing-a-model` | hagent | Licence of this repository | hagent |

## What the adaptations change

- They remove the parts that need a person: "ask your human partner",
  the handoff of a plan, and the announcements.
- They remove references to other skills and files of the source that
  this library does not have, and the source's file paths.
- They replace the examples that print secrets or read credential
  files, so that the artifact scanner of the harness accepts them.
- They add the turn model: a turn ends, and the next turn reads only
  what the agent wrote down.

## Rules for a library skill

- The frontmatter has `name` (the folder name) and a precise
  `description` that says when to use the skill. An adapted skill also
  has `license` and a `LICENSE.txt` with the full terms and the
  copyright line in its own folder, so the notice travels with the skill.
- The body is short: aim for less than about 4 kB.
- No hagent tool names and no hagent file layout. Write "see the app
  skills" where the mechanics matter.
- No model IDs of a provider. They change too often.
- Our own skills use ASD-STE100 style. An adapted skill can keep the
  wording of its source.
- Do not remove or rename a skill without a migration that changes the
  definition field `library_skills` of each agent and the stored setting
  `library_skills_default`. The save of a definition refuses a name that
  the library does not have, so an old name blocks each save of the agent
  until it goes. A turn skips the name. A create or a reset leaves the
  name out of the default set and logs a warning.
- Do not remove a skill of the default set (`DEFAULT_LIBRARY_SKILLS`)
  without a change of that list. The image build and the app start check
  that the folder holds each skill of it.
- Each skill passes the artifact scanner of the harness.
  `app/tests/test_skills_library.py` checks the format, the scanner, the
  rules above and this table.
