
<!-- BACKLOG.MD GUIDELINES START -->
<!-- backlog.md-instructions-version: 1.49.3 -->
<CRITICAL_INSTRUCTION>

## Backlog.md Workflow

This project uses Backlog.md for task and project management.

**For every user request in this project, run `backlog instructions overview` before answering or taking action.**

Use the overview to decide whether to search, read, create, or update Backlog tasks.

Before task lifecycle actions, read the matching detailed guide:
- `backlog instructions task-creation` before creating or splitting tasks
- `backlog instructions task-execution` before planning, changing status or assignee, adding a plan or implementation notes, or implementing task work
- `backlog instructions task-finalization` before checking acceptance criteria, writing final summaries, or moving tasks to terminal statuses

Use `backlog <command> --help` before running unfamiliar commands. Help shows options, fields, and examples.

Do not edit Backlog task, draft, document, decision, or milestone markdown files directly. Use the `backlog` CLI so metadata, relationships, and history stay consistent.

</CRITICAL_INSTRUCTION>
<!-- BACKLOG.MD GUIDELINES END -->

# Agent notes for hagent

hagent is an agent manager for Home Assistant (HA). Read `docs/design.md`
before you change the architecture. Do not add features that serve only one
use case. Agents build use-case logic from the generic primitives.

## Layout

- `components/hagentd/`: the hagent app (the machine harness, the channel of
  each machine and the management UI back end). A machine is the system
  container of one agent.
- `components/default-template/`: the default agent and its machine image.
  The channel API is the only contract with an agent. Keep imports separate in both
  directions (ADR 2026-12-29).
- `deploy/standalone/`: the image and the install guide of the app.
  `deploy/machine/`: the set-up of Incus.
- `components/integration/custom_components/hagent/`: the HA integration. HA
  Core loads it with its own interpreter. It must not import the app.
- `components/integration/pyproject.toml`: a separate uv project for the
  integration tests, because HA Core pins conflict with the app. `tests/` runs
  with pytest-homeassistant-custom-component (HA Core 2026.10.4).
  `tests_ha2611/` and mypy run against HA Core 2026.11.1.
- `docs/link.md`: the link protocol between the app and the integration.

The app and the integration use Python 3.14, the version that HA Core requires.
The default agent uses Python 3.13 in its own uv project.

- `components/hagent-cli/`: hagent-cli, the program of each machine for the
  channel (Rust). A new channel route needs a command in its `src/table.rs`.
  `docs/hagent-cli.md` is generated from this table.
- `components/playground/`: the whole of hagent with a throwaway Home Assistant in
  containers and its machines in the real Incus, for a test by hand
  (`mise run playground`) and by a program (`mise run playground:test`). The app has no code for it. To try a branch on the
  shared playground, run `mise run playground:service status`, then `… update <branch>`.
  `mise run room-tests` plays talks in a room with real models on a playground of its own.
- `components/web/`: the management UI (React, TanStack, Vite). Read
  `components/web/README.md` before you change it.
- `docs/backlog/`: work tracking. Use the `backlog` CLI, not direct edits.
  `backlog.config.yml` in the root holds its settings and the path of the
  folder.
- `docs/changes/`: the CHANGELOG fragments (see "CHANGELOG, migrations and
  releases").
- `docs/spikes/`: the experiments of finished tasks. No check runs them.
- `docs/design.md`: the design. `docs/design-machine.md`: the design of the
  machine harness.
- `docs/api.md`: the management API contract. Update it when you add or
  change a route.

## Tools

mise installs the tools (`mise install`). uv manages Python and
dependencies. Run `mise run setup` once to sync dependencies and install the
pre-commit hooks.

## Checks

The landing runs the full check, `mise run check`. It runs:

- `ruff check` and `ruff format --check`: lint, static analysis (including
  security rules) and formatting.
- `mypy` in strict mode: type checking.
- `pytest`: tests.
- the checks of hagent-cli (`check-cli`): rustfmt, clippy, `cargo test` and
  the tests against the channel of the app.
- `check-agent` for the default agent.
- the integration type check and tests (`typecheck-integration`,
  `test-integration`).
- `npm run check` in `components/web/`: eslint, prettier, tsc and vitest.

pre-commit runs ruff and ty on each commit, and eslint, prettier and tsc
when a commit changes `components/web/`. ty is a fast type checker. Strict mypy
runs only in `mise run check`. `docs/tooling.md` gives the reason.

### When to write a test

- Write one test for a new rule of the product, at the lowest layer that proves it. First look for a test that you can extend.
- Approval, scope, secrets, budget, lost data, migrations of real data, the link and the channel always need a test.
- Write no test for texts, labels, layout, log lines, documents, mocks, private helpers or what a type check proves.
- Use two edge values, not a long table. Delete the tests of a removed feature.
- A test costs at most 1 CPU second. A real process, git, HA or app start needs a reason.
- An agent runs only the test files of its change, one time. The landing runs the full check.
- The full check fails when the test lines are above the bound in `scripts/check_bounds.json` plus 10 %. Delete first. A higher bound needs a reason in the commit.

## CHANGELOG, migrations and releases

Parallel branches must not edit the same lines. Two rules follow:

- CHANGELOG: each change adds its own fragment file to `docs/changes/`, for
  example `docs/changes/TASK-96.md`. A fragment holds one or more Markdown
  bullets. Do not edit `CHANGELOG.md`, and do not add an
  `## Unreleased` section. `docs/changes/README.md` gives the rules.
- Migrations: a new migration file has a timestamp version, the UTC time of
  its creation: `$(date -u +%Y%m%d%H%M%S)_<name>.sql`. The existing
  four-digit versions stay. Do not add a new four-digit version.
  `components/hagentd/README.md` ("How to add a migration") gives the rules.

`components/hagentd/tests/test_changelog.py` fails on an `## Unreleased` section
or a bad fragment. `components/hagentd/tests/test_migrations.py` fails on a new
four-digit version or on two migrations with the same version.

To release, run `mise run release X.Y.Z`. The task writes the section
`## X.Y.Z` in `CHANGELOG.md` from the fragments and sets the version in the
file `VERSION`.
Then it deletes the fragments. It does not commit. Review the diff and
commit it as `chore: release X.Y.Z`.

## Rules

- Safety: the app has administrator access to HA. Every tool call must pass
  the runtime scope check. Each new tool needs a test that proves an
  out-of-scope call never reaches HA.
- Never commit secrets or `.env` files.
- Tests must not need a live HA instance or a provider API.
- No test may depend on the speed or the load of the machine. Wait for an event
  with a long guard time, use a fake clock or count the steps.
- The repository is public. Do not commit personal names, entity IDs or
  details of a real home.
- Do not link to local paths outside the repository.
- Write documents in ASD-STE100 style: short sentences, active voice, and a
  definition for each technical term at first use.
