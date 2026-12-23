# Run machine agents only

## Context and Problem Statement

ADR 2026-12-08 "Host several agent harnesses behind one surface" made the
app a surface with harnesses behind one interface. A harness is the part
of the app that runs one kind of agent. The app has three harnesses:

- `pipeline`: handlers, rules and sub-agents in the app (ADR 2026-11-22).
- `code`: an agent repository with a `handle()` function, a worker in a
  bubblewrap sandbox and conversation turns in the app (ADR 2026-11-28).
- `machine`: a system container (machine) that runs its own harness
  behind a minimal outer shell (ADR 2026-12-08 "Add a sandbox harness with
  a minimal outer shell").

By 2026-12-18 all live agents ran as machine agents on the VM install
(ADR 2026-12-08 "Run hagent on a dedicated VM next to HA"). The
Climate agent and the Occupancy agent run their code-agent repositories in
their machines with the code-agent runner (TASK-241.1). No live agent uses
the pipeline harness or the in-app code harness. The HA app install runs
version 0.6.0 and has no live agent.

The two unused harnesses hold more than half of the app code. Each
change to the surface must keep them working, and the test suite runs
their tests. The knowledge stores serve only these two harnesses: machine
agents have none (ADR 2026-12-10 "Give each agent type its own knowledge
stores").

## Decision

hagent runs machine agents only. The operator decided this on
2026-12-18 (TASK-255).

**These parts go:**

- The pipeline harness: handlers, rules and backtests, sub-agents, forks,
  the manage tools and the pipeline guardrails.
- The in-app code harness: the worker, the conversation turns, the goal
  verifier, the trajectory judge, the brain storage in the app, the
  bubblewrap sandbox, workspaces and environments.
- The knowledge stores: the store package, sqlite-vec and the embedding
  model settings.
- The HA app (add-on) packaging: the add-on metadata, the AppArmor
  profile and the code paths that only an app install uses.
- Their routes, settings, UI screens, tests and backlog tasks.

**These parts stay, because the machine path uses them:**

- The machine harness, the default machine agent and the machine image.
- The code-agent runner (`machine-agent/src/hagent_runner/`), the client
  library `hagent` (`client/`) and the repository format (`agent.toml`
  and `handle()`). The generator of the client library moves out of the
  code harness package.
- Repository push (`repos/`, `github/`), because machine agents push
  their repositories through the app (TASK-241.7).
- The surface parts that the machine channel uses: the router, the
  scheduler and triggers, outputs, pins, skills, providers, the meter and
  the budget, the HA connection and the scope check.
- The HA integration and the link: outputs, devices, `hagent.invoke`,
  AI Task, conversation entities and the radio tap.
- The container image. The VM install runs it under a service manager.

**Data.** A new migration drops the tables of each removed part. The old
migrations stay, so a database of any earlier version still upgrades. An
agent of a removed kind in a database does not stop the app start. The
app shows it as not supported.

**Non-goals.**

- This decision does not remove the harness interface. The machine
  harness stays behind it. A later decision can fold the interface into
  the surface.
- This decision does not move or delete the data of the HA app install.
  That install stays at 0.6.0 until the operator removes it.

**Accepted costs.**

- No path leads from the HA app install to a later version. The operator
  moves an agent to the VM install by hand.
- An agent repository runs only through the runner in a machine. A
  client library call without a channel path fails with
  `no_machine_equivalent` (design-machine section 20.5).
- A user without a host for system containers cannot run hagent.
- Work on code turns that is open or recent ends: prompt caching,
  compaction and the goal verifier of code turns.

## Alternatives Considered

- **Keep all three harnesses.** No removal work. But each change to the
  surface must keep two unused harnesses working, and the full test suite
  stays slow (TASK-236). The HA app install would need releases that no
  agent uses.
- **Hide the unused harnesses behind a flag.** The UI gets smaller. The
  code, the tests and the cost of each change stay.
- **Remove the runner and the client library too.** The app gets
  smaller. But the Climate and Occupancy agents then need a rewrite as
  plain machine programs before the next deploy.
- **Keep the knowledge stores for later machine use.** No machine agent
  uses them now. A machine agent can run its own store in its machine. If
  a shared store becomes necessary, a new decision adds one.

## More Information

- Replaces ADR 2026-11-22 "Make agents self-configuring, with a skill
  library and sub-agents" and ADR 2026-11-28 "Make agents code-first",
  except for the repository format that the runner uses.
- Changes ADR 2026-12-08 "Host several agent harnesses behind one
  surface": the machine harness is the only harness.
- Changes ADR 2026-12-08 "Run hagent on a dedicated VM next to HA": the
  HA app packaging no longer stays.
- Replaces ADR 2026-12-10 "Give each agent type its own knowledge stores".
- The code-specific ADRs of 2026-12-02, 2026-12-09 and 2026-12-11 no
  longer apply.
- ADR 2026-12-23 "Keep agent programs out of this repository" replaces the
  part that keeps the default agent, the runner, the client library and the
  repository format.
- Backlog: TASK-255 and its subtasks.
- Revisit if a use case needs an agent that a machine cannot run, for
  example an install without a host for system containers.
