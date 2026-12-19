# Host several agent harnesses behind one surface

## Context and Problem Statement

hagent has two agent kinds:

- **Pipeline agents** (ADR 2026-11-22): a handler pipeline with rules,
  templates and model turns that the app runs.
- **Code agents** (ADR 2026-11-28): a Python entry function in a git
  repository, a warm sandbox worker, and a conversation that writes and
  fixes the code.

The two kinds grew inside one app with no boundary between them. The app
checks the kind in about 57 places in 30 files, and the frontend checks it
in about 21 places in 14 files. Pipeline-only packages (`rules/`,
`pipeline/`, `backtest/` and most of `turns/`) hold about 17,000 lines,
and code agents import a few helpers from `turns/`.

The operator wants a third kind (ADR 2026-12-08 "Add a sandbox harness
with a minimal outer shell"). A third set of kind checks would make each
change touch three code paths. The operator decided (2026-12-08): make the
app "a surface that supports multiple harnesses", keep common
infrastructure and UX common, and keep the common part small where that
is sensible.

### Terms

| Term | Meaning |
|---|---|
| Harness | The code that runs one agent kind: how an agent starts, gets work, thinks, acts and stops. |
| Surface | The part of the app that every harness uses: the agent registry, the operator UI, the budget, the HA link and the scope check. |
| Harness interface | The Python protocol between the surface and a harness. |
| Harness descriptor | The data that a harness gives to the surface and the UI: its kind name, its definition fields, its tabs and its capabilities. |

## Decision

The app becomes a surface with harnesses behind one harness interface.
Each agent kind is one harness. The first two harnesses are `pipeline`
and `code`.

**The surface owns:**

- the agent registry, the common definition fields (name, kind, mode,
  operator instructions, budget, HA level and scope, peers) and the
  definition store;
- the provider calls, the meter and the budget: every model call of every
  harness goes through the surface;
- the HA connection, the state cache, the runtime scope check, the tool
  audit and the own-write tracking;
- the link to the integration and the output entities;
- triggers (ADR 2026-12-05), peer messages and pins;
- the operator UI shell: the agent list, the chat, the Inspect and Report
  views, Settings and diagnostics;
- versions, revert and backup of agent state, through operations that
  each harness implements.

**A harness owns:** its definition fields, its runtime, how a wake or a
chat message reaches the agent, its state on disk, its own tabs in the
UI, and its part of revert.

**The harness interface** has these operations at minimum: describe
(the harness descriptor), validate a definition, provision, start, stop,
deliver a wake or a chat message, report status, list versions, revert,
and remove. The surface never checks the kind of an agent. It calls the
harness of the agent.

**The UI** reads the harness descriptors from the API. A descriptor
names the tabs and the definition fields of the kind. The frontend has no
kind checks, except in the components of one harness.

**Minimal common part.** A feature goes into the surface only when two
harnesses use it or the safety model needs it (scope, budget, audit).
Code that only one harness uses moves into that harness package. The
helpers that code agents take from `turns/` move to a common package
first.

**Pipeline harness.** The pipeline harness stays and keeps its
behaviour. It moves behind the interface with no feature change. This
decision does not retire it.

**Order.** The refactor comes before the third harness, and it changes no
behaviour: the full test suite passes with no change to test
expectations.

Accepted costs:

- One refactor across the router, the agents service, the API and the
  frontend before any new feature.
- Some code moves between packages, so open branches can conflict. Small
  steps, merged one at a time, keep that cost low.

## Alternatives Considered

- **Keep the kind checks and add a third branch.** No refactor cost now,
  but each later change touches three code paths, and the third harness
  has very different needs (no worker, no repository tools).
- **Retire the pipeline harness first.** It removes about 17,000 lines,
  but the operator wants it kept as a harness. A clean interface also
  makes a later retirement a removal of one package.
- **Run each harness as a separate service.** Strong separation, but the
  budget, the scope check and the HA link would need a network protocol
  between services, and the operator would run several services.

## More Information

- 2026-12-09: the operator decided that settings are per harness. Only
  provider settings (keys, credit, prices, routing) and generic UX
  settings stay common. Models per job type, budgets, quotas, guardrails
  and limits are settings of each harness, on a Settings tab of that
  harness. The surface still enforces budgets and limits; only the values
  are per harness. Backlog: TASK-208.4.

- ADR 2026-11-28 "Make agents code-first" (the code harness).
- ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell" (the
  third harness).
- ADR 2026-12-08 "Run hagent on a dedicated VM next to HA" (deployment).
- Backlog: TASK-208 and its subtasks.

- 2026-12-18: changed by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`): the machine harness is the only harness.
