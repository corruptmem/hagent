---
id: TASK-66.3
title: Per-agent Python environment and base template
status: Done
assignee:
  - '@builder-66.3'
created_date: '2026-11-28 04:39'
updated_date: '2026-11-28 14:00'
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
- [x] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [x] #2 The app builds environments with wheels only (`--no-build`); a test proves that an sdist-only package is refused
- [x] #3 The sandbox sees the environment read-only at /env and has no pip or uv on its path
- [x] #4 A failed build or import check keeps the old environment in force
- [x] #5 Two agents with the same packages share cache files (no second copy on disk)
- [x] #6 The app builds each environment only from its stored approved pyproject.toml and uv.lock, never from the files in the tree
- [x] #7 The sandbox image holds a uv-managed CPython 3.14, and each agent environment uses it
- [x] #8 The image makes the mount points /code, /repo, /env and /shared/skills in the sandbox root
- [x] #9 The uv-managed CPython 3.14 in the sandbox root ships its standard library .pyc files, so the read-only root needs no compile step. The app compiles each agent environment with the base sandbox interpreter (-I -S -m compileall), not uv.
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

5. Fix round 2: uv runs without --compile-bytecode. The builder compiles after verify with the base sandbox Python (-I -S -m compileall -q -j 0); a file that does not compile fails the build. The switch is cancel-safe, and the start-up cleanup holds the build lock. See the notes.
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

Fix round 2 (review66.3, verdict: accept with fixes). Commit 2f6f621.

- B1: removed --compile-bytecode from the uv argv. A probe showed that uv starts the interpreter of the new build to compile, and that interpreter runs the import lines of each .pth file, as the app. New step after verify and before the import check: <SANDBOX_PYTHON_HOST> -I -S -m compileall -q -j 0 <build>/lib/python3.14/site-packages. It has its own session, a clean environment (PATH, LANG), umask 022, and the time limit and kill path of uv (shared helper EnvBuilder._run). A non-zero exit fails the build with the stage compile. Probe on the real base template (690 MB build): compileall exit 0, one SyntaxWarning (sympy). So the strict choice does not break the template. Tests: test_a_pth_file_does_not_run_in_the_app (build ok, marker absent, .pyc present) with the control test_the_pth_fixture_runs_in_the_build_interpreter (<build>/bin/python writes the marker), and test_a_file_that_does_not_compile_fails_the_build. Both main tests failed on the old code.
- B1, other places: no other step of the app starts the interpreter of a build or imports from it. verify and top_level_modules only read files. check.py runs in the sandbox. uv never starts the build interpreter without --compile-bytecode, because each build folder is new.
- S1: the build keeps the future of the switch thread. The finally block waits for it, then removes the build only when current does not name it. Test: test_a_cancel_during_the_switch_keeps_the_new_build (failed on the old code).
- S4: new EnvService.cleanup holds the build lock. EnvsComponent._start_all calls it. Test: test_no_build_runs_during_the_start_cleanup (two settings PATCH calls with a 0.5 s fake cleanup; failed on the old code).
- S2: the migration test now opens the upgraded 1390 database with Database.open and calls EnvStore.ensure twice, the second time with a changed template. The first copy stays.
- S3: design-code-first 8.1 and 8.2 and docs/api.md name the compile step, the stage compile, and why uv must not compile.
- N3: test_the_default_sandbox_argv_has_no_env_bind pins the full default argv. The list is the same item for item as the argv of impl2.
- Open point for the lead: AC #9 still says that uv compiles each environment (--compile-bytecode). The app now compiles with compileall. The AC text needs a change before the check.

Release checklist (N1, AppArmor; verify on HA OS with the Supervisor profile):
1. One code agent with the base template builds with code_agents on (event env_built). The build files share inodes with /data/uv-cache.
2. The import check passes. This proves that bwrap (child profile) can --ro-bind /data/envs/<id>/b-* at /env.
3. python -m hagent_app.sandbox exits 0, with python314 ok.
4. The compile step (/opt/sandbox-root/opt/python/3.14/bin/python3.14 -I -S -m compileall) runs under the main profile and writes the .pyc files of the build.
5. The kernel log shows no AppArmor DENIED line for the app during steps 1 to 4.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each code agent gets its own Python environment, behind the code_agents flag. The app builds it in the background from the stored, operator-approved env/pyproject.toml and env/uv.lock only: uv sync --frozen --no-build (wheels only, no package build code), one shared hard-linked cache, a clean environment, the uv-managed CPython 3.14 of the sandbox root. uv does not compile; the app compiles with the base interpreter (-I -S -m compileall), so no .pth file of a wheel runs in the app. pip and uv are refused in a build, an import check runs in the sandbox with the build read-only at /env, and only then does the build come into force; any failure keeps the old build. The image adds CPython 3.14.8 without pip and the mount points /code, /repo, /env and /shared/skills. Verified: mise run check (2683 app, 61 integration, 397 frontend tests), the real template built in the image for two agents, an independent review (one blocking finding, the .pth hole, fixed with a test) and a re-review (accept). Open for release: the AppArmor checklist in the notes.
<!-- SECTION:FINAL_SUMMARY:END -->
