---
id: TASK-66.3
title: Per-agent Python environment and base template
status: In Progress
assignee:
  - '@builder-66.3'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 13:31'
labels:
  - code-first
dependencies:
  - TASK-66.2
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: high
type: feature
ordinal: 80000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each code agent gets its own uv environment at /data/envs/<agent ID>/, built from the protected `env/pyproject.toml` and `env/uv.lock` with a shared uv cache (design section 8). The image ships a uv-managed CPython 3.14 in the sandbox root, the base template and the client library wheel.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 The app builds environments with wheels only (`--no-build`); a test proves that an sdist-only package is refused
- [ ] #3 The sandbox sees the environment read-only at /env and has no pip or uv on its path
- [ ] #4 A failed build or import check keeps the old environment in force
- [ ] #5 Two agents with the same packages share cache files (no second copy on disk)
- [ ] #6 The app builds each environment only from its stored approved pyproject.toml and uv.lock, never from the files in the tree
- [ ] #7 The sandbox image holds a uv-managed CPython 3.14, and each agent environment uses it
- [ ] #8 The image makes the mount points /code, /repo, /env and /shared/skills in the sandbox root
- [ ] #9 The uv-managed CPython 3.14 in the sandbox root ships its standard library .pyc files, so the read-only root needs no compile step; uv compiles each agent environment (--compile-bytecode)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Base template: app/src/hagent_app/envs/template/{pyproject.toml,uv.lock}, locked with uv 0.13 --no-build, linux x86_64 only. Test: every package has a cp314/abi3/py3 wheel; no pip or uv.
2. Migration 1400: table code_envs (approved pyproject and lock per agent, digest, build state). The first sync copies the template into the database once; the app never reads the shipped template again for that agent. Upgrade test.
3. render.protected_files takes the stored env files; an agent from TASK-66.2 with the placeholder gets the template with an operator commit.
4. Builder (hagent_app.envs.builder): writes the stored files to an app-owned project folder, runs uv sync --frozen --no-build --no-install-project --compile-bytecode --link-mode hardlink --no-config --no-python-downloads --python <sandbox CPython host path> --cache-dir /data/uv-cache with an explicit clean environment, into /data/envs/<id>/<build>/; checks Python 3.14, no pip or uv; runs the import check in the sandbox (/env read-only bind, Python 3.14); switches the current link atomically; on failure keeps the old one. Kill the uv process group on cancel; clear half-built folders at start.
5. Launcher: opt-in read-only binds and interpreter, default argv unchanged.
6. Envs component: builds only with code_agents on, one build at a time, not awaited at start; skip when the built digest equals the approved digest. Events env_built and env_build_failed in code_repo_events.
7. Image: uv-managed CPython 3.14.8 in /opt/sandbox-root/opt/python with a version-free link, pip removed, mount points /code /repo /env /shared/skills, stdlib .pyc assertion. Extend python -m hagent_app.sandbox checks. Build the image to verify.
8. Tests offline with local wheels: sdist refused and no build code runs, failed build/check keeps old env, shared cache inodes (with the image UV_* variables set), tree files ignored, flag off does nothing, sandbox /env read-only.
9. Docs: design-code-first 8, api.md Code agents section, design.md where touched. Defer the client library wheel to TASK-66.5.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built (commits b7b9e08, 4c15859, eced622, cc6d801):
- Launcher: opt-in ro_binds and interpreter on launcher.run, Sandbox._run and run_scratch. The default argv does not change.
- hagent_app.envs: base template (16 libraries, 37 locked packages, uv 0.13 lock --no-build, Linux x86-64 only), EnvStore (table code_envs, migration 1400; template copied once per agent), EnvBuilder (uv sync --frozen --no-build --no-install-project --compile-bytecode --link-mode hardlink --no-config --no-python-downloads, explicit environment, refuses pip and uv, import check, atomic current link, previous kept for running workers), SandboxImportCheck (scratch run, build read-only at /env, CPython 3.14, 4096 MiB, 64 processes, 600 s), EnvService and EnvsComponent (only with code_agents on, one build at a time, in the background; failed digest tried again only at app start).
- Repository: env/pyproject.toml and env/uv.lock render from code_envs. A TASK-66.2 agent with the placeholder gets the template with one operator commit.
- Image: uv-managed CPython 3.14.8 at /opt/sandbox-root/opt/python/3.14, /usr/local/bin/python3.14, pip and ensurepip removed, mount points /code /repo /env /shared/skills, RUN assertions. python -m hagent_app.sandbox has the check python314.
- Events env_built and env_build_failed in code_repo_events. No new route.

Evidence:
- mise run check (TMPDIR=/dev/shm/hagent-66-3): exit 0. 2678 passed, 6 skipped; integration 51 and 10 passed; frontend 397 passed.
- app/tests/test_code_envs.py (28 tests, offline uv on local wheels, real bwrap) and test_migration_1400.py.
- Docker image local/hagent:task-66.3 built. In it, as root with seccomp and AppArmor unconfined: python -m hagent_app.sandbox exit 0 with python314 ok. An end-to-end run built the real template from PyPI for two agents (13.6 s and 6.4 s), passed the sandbox import check of all template modules, and showed the same inode for numpy/__init__.py in both builds. /data used 1.1 GB for both.

Not done or deferred:
- The client library wheel in the image and the template dependency on hagent: TASK-66.5 generates the library.
- TASK-66.9 must run uv lock with --no-build (resolution can build an sdist).
- TASK-66.4: the worker uses /usr/local/bin/python3.14 -I and site.addsitedir('/env/lib/python3.14/site-packages'); bin/python of the venv names the app path. It binds builder.current(agent) (a real folder) at /env.
- No route shows the build state yet (TASK-66.13). An agent delete does not remove /data/envs/<agent ID>.
- The smoke check in the image did not run with the Supervisor AppArmor profile, only with apparmor=unconfined.

Second round:
- Fixed a hang in EnvsComponent.idle and ReposComponent.idle (the TASK-66.2 code had the same pattern). A gather of done tasks did not yield, so the loop spun before the done callbacks removed the tasks. test_code_envs hung in about 1 run in 5. After the fix, 60 runs of the failing test and 10 runs of test_code_envs plus test_code_repos passed.
- The template test accepts only an any wheel or a manylinux x86_64 wheel.
- mise run check again: exit 0. 2678 passed, 6 skipped; integration 51 and 10 passed; frontend 397 passed.
- AppArmor: hagent/apparmor.txt gives the main profile a bare file rule (as docker-default), and only /usr/bin/bwrap changes profile. So uv, the sandbox CPython that uv runs, and the writes to /data/envs and /data/uv-cache stay in the main profile, as git does today. The end-to-end run under the real profile (apparmor_parser -r, apparmor=hagent) did not run: the session had no permission to load a host AppArmor profile. The image runs used apparmor=unconfined.
- For TASK-66.4: the import check is a scratch run with the outer UID of the agent. RLIMIT_NPROC counts each task of that UID, so an import check during a reload shares the thread budget with the running worker of the same agent.
- The change from the placeholder to the template is an operator commit at the next sync. It also happens with code_agents off, and only for code agents.
- Pipeline tests did not change. The test edits are the code-agent tests (new protected_files signature) and the component list in test_http_server.
- The integration venvs of this worktree were damaged (homeassistant without components/network; .venv-ha2611 without propcache). A reinstall repaired them; no code changed.
- /data/uv-cache and /data/envs use about 1.1 GB for two agents, and HA backups include /data. A later task can exclude them from backups: a missing build builds again.
- The image local/hagent:task-66.3 stays on the host.
<!-- SECTION:NOTES:END -->
