# Ship the skill library with the app, with a selection for each agent

## Context and Problem Statement

Section 15 of `docs/design-code-first.md` planned one shared skill
repository, `/data/shared-skills/`. The operator would change it in the
management UI, and each code agent would read all of it.

The operator decided on 2026-12-02 (TASK-115): advice on how to build an
agent that does not change when hagent changes goes into a **skill
library**, not into the app prompt. A **library skill** is one skill of
this library, in the Agent Skills format. Some library skills come from
public sources under the MIT licence. Each agent needs only some of them.

### Terms

| Term | Meaning |
|---|---|
| Skill library | The folder `skills-library/` of the repository. The image copies it next to `app/`. |
| Library skill | One skill of the skill library. |
| Selection | The definition field `library_skills` of a code agent: the names of the library skills that its turns load. |
| Default set | The installation setting `library_skills_default`: the selection of a new code agent. |

## Decision

1. The skill library ships with the app, as files of the repository. A
   release changes it. The operator does not edit it in the UI.
2. Each code agent has a selection in the definition field
   `library_skills`. The field is in `[core]` of `agent.toml`. So the agent
   can change its selection, and the judge of TASK-109 checks each change.
   A name that the library does not have fails the deterministic check,
   with no judge call.
3. A new code agent gets the default set. The operator sets it. Unset,
   it is each skill of the library at TASK-115. A migration gives this set
   to each code agent that has no selection.
4. Each turn loads the selected skills with a third source of the harness
   `Skills` capability, after the private skills and the app skills. A
   private skill of the same name wins. A selected name that the library
   no longer has is skipped. It never stops a turn.
5. The skills are read-only to the agent. The folder is outside the
   repository of the agent, the file tools see only the repository, and
   the sandbox does not bind the folder.

Tradeoffs:

- A new library skill needs a release. The operator cannot add one in the
  UI. The skills hold advice that changes slowly, so a release is enough.
- A new library skill is not in the selection of an existing agent. The
  operator or the agent adds it.
- The agent can drop a library skill from its own selection. The judge
  sees the change, and the operator instructions can forbid it.

## Alternatives Considered

- **One shared repository that the operator edits (section 15).** It needs
  an editor, an export of the old skill library and a commit path. The
  library holds advice that the repository reviews like code, so a release
  fits better.
- **Load each library skill for each agent.** The catalogue of each turn
  grows with the library, and the operator cannot leave out a skill that
  does not fit an agent.
- **Keep the selection outside `[core]`, in a table of its own.** A table
  outside `[core]` has no definition version, so the UI and a migration
  cannot change it.

## More Information

- Backlog: TASK-115, TASK-66.12.
- The library: `skills-library/README.md` (source, licence and
  attribution of each skill).
- The code: `app/src/hagent_app/skills_library.py`, `turn_skills` in
  `app/src/hagent_app/code/conversation.py`.
- The migration: `20261202120832_library_skills.sql`, with a revert file.
