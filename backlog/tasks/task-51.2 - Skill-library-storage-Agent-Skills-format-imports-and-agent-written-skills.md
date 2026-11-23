---
id: TASK-51.2
title: 'Skill library: storage, Agent Skills format, imports and agent-written skills'
status: Done
assignee:
  - '@claude'
created_date: '2026-11-22 23:42'
updated_date: '2026-11-23 01:03'
labels:
  - feature
dependencies: []
parent_task_id: TASK-51
priority: high
ordinal: 56000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Read docs/decisions/2026-11-22-make-agents-self-configuring-with-skills-and-sub-agents.md. A skill is a named, versioned Markdown instruction document (SKILL.md with name and description, optional files) following the published Agent Skills format. Shared library (operator) plus per-agent skills that an agent writes, visible to that agent and its sub-agents; the operator can promote one. Operator imports from a URL or a Git repository (pinned version, recorded source, read-only for agents). Tools: list, load, write skills. Definitions reference skills by name and version (fallback skills now; handlers later). Skill text from the internet or agents is untrusted data, never grants a scope or tool.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Storage with versions, history and visibility (shared, agent-owned, sub-agent inherited); migration number 1310
- [x] #2 Operator import from URL and Git with source, version pin, size limits, safe fetch (no SSRF to internal hosts, archive limits) and re-import/update; tests with fakes, no network
- [x] #3 Tools skill.list, skill.load, skill.write with scope tests (an agent never sees another agent's skills)
- [x] #4 Core fallback skills references are loaded into the fallback turn; management UI library screen (browse, import, view, promote, delete) with help text
- [x] #5 docs/design.md and docs/api.md updated; mise run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Package app/src/hagent_app/skills: format.py parses and checks SKILL.md (Agent Skills format: YAML front matter with name and description, optional license, compatibility, metadata, allowed-tools; the app keeps allowed-tools as text and never uses it). Size limits for SKILL.md, files and the whole skill.
2. Migration 1310_skills.sql: table skills (id, name, owner_agent_id NULL for shared, source kind operator/url/git/agent, source URL, Git ref and path, pinned commit or content hash, promoted_from, current version, timestamps) and skill_versions (skill_id, version, description, SKILL.md text, files JSON, sha256, author, note). Unique name for each owner (partial indexes). Agent delete keeps the agent row, so skills stay and the operator can promote or delete them.
3. skills/store.py (SQL) and skills/service.py: list, read, versions, operator create from text, import, update (re-import), promote (move to shared, keep history), delete; agent write (new skill or new version of an own skill only). Visibility: own skills, then the skills of each ancestor (sub-agent inheritance through a lineage hook that 51.5 fills; default: no parent), then shared. The nearest owner wins for one name.
4. skills/fetch.py: safe fetch. HTTPS only, DNS resolved once and every address checked (no loopback, private, link-local, reserved, multicast; IPv4-mapped too), the connection pinned to the checked address, redirects followed by hand with a new check, size and time limits. Archive import (zip, tar.gz) with member count, total size, file size, path and type checks. Git import through the git CLI with protocol https only, http.curloptResolve pinned to the checked address, no redirects, no hooks, no submodules, a byte watchdog and a time limit; pin = commit SHA. Fetchers are injectable, so tests use fakes and a local repository; no network.
5. Tools group 'skills' (off by default, so existing agents do not change): skill.list, skill.load (a file or a version too), skill.write (own namespace only; writes, so a dry run does not write). ToolEnv.skills. Scope tests: an agent never lists, loads or writes the skills of another agent; an out-of-scope call never reaches the store.
6. Definition field skills: references by name and optional version (fallback skills now; 51.1 moves them into the core). PromptBuilder reads them through ToolEnv.skills and puts them into the base prompt as untrusted guidance blocks (fenced, with source line). A skills hash joins the definition hash only when skills exist, so current epochs do not change.
7. Management API api/skills (list, read, version, create, import, update, promote, delete), SkillsComponent in default_components, test_http_server list, docs/api.md.
8. UI: Skills screen (browse, filter, import from URL/Git/text, view versions and files, promote, delete) with help text in help.ts; definition form controls for tools.skills and skills with help text.
9. docs/design.md (sections 7, 8, 13.7 skill library, 19) and docs/api.md. Dockerfile installs git. pyyaml becomes an app dependency.
10. Merge impl2, mise run check, notes and final summary.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions:
- Tool group name is 'skill' (tools skill.list, skill.load, skill.write), so that approval refs such as skill.write validate. It is off by default, so existing agents do not change.
- Name resolution goes down the owner chain: shared, then ancestors from the top parent, then the agent. The first owner wins. An agent cannot write a name that an earlier owner uses (skill_read_only / name_taken). This stops an agent from replacing a fallback skill that the operator chose. Promote fails on a shared name clash.
- Sub-agent inheritance uses a lineage hook (SkillLibrary.lineage, SkillsComponent.lineage). Task-51.5 sets it. Tests use a fake lineage.
- Fallback skills: definition field skills (name, optional version), max 20. Task-51.1 can move it into the core; the only call site is build_skill_context in turns/prompt.py. A save does not check that the skill exists; the prompt shows 'Not available to this agent'.
- The prompt loads fallback skills through ToolEnv.skills with the invocation agent ID. Operator-written shared skills are instructions; imported and agent skills carry an untrusted-guidance line. The skill identity joins the definition hash only when the definition names skills, so existing epochs do not change.
- Promote moves the skill (keeps history), it does not copy it.
- Operator can also create and edit a shared skill from SKILL.md text (source operator), and preview an import (dry_run).
- Imports: HTTPS only, public addresses only (ipaddress is_global after IPv4-mapped unwrap), resolver pins the checked address, redirects re-checked, trust_env off. Git: git CLI with no system/global config, protocol https only, no redirects, http.curloptResolve pin, byte watchdog plus a final size check, time limit. The Dockerfile now installs git and ca-certificates. pyyaml became an app dependency.
- Text files only. Binary files, links and unsafe paths are skipped and reported.
- The skills of a deleted agent stay (agent rows are soft-deleted); the operator can promote or delete them.

Evidence:
- AC1: app/tests/test_skills.py (test_versions_history_and_no_op_write, test_an_agent_never_sees_another_agents_skills, test_sub_agents_inherit_the_skills_of_their_ancestors, test_promote_moves_a_skill_and_keeps_history), migration 1310_skills.sql. Note: the lineage hook is tested but not connected in app.py. Task-51.5 must set SkillsComponent.lineage; until then, no agent has ancestors.
- AC2: test_skills.py import tests (FakeHttp, FakeGit, zip and tar.gz limits) and app/tests/test_skills_fetch.py (address checks, resolver, local HTTP server with redirects and limits, git command and environment, real git on a file:// repository with byte and file limits). No network.
- AC3: app/tests/test_tool_executor.py skill cases in test_out_of_scope_call_never_reaches_ha_or_a_store (h.store_calls() includes the skill spy), test_skill_list_uses_the_invocation_agent, write/load/dry-run/approval tests.
- AC4: test_fallback_skills_go_into_the_base_prompt, test_fallback_skill_of_another_agent_injects_nothing, test_agent_cannot_replace_a_fallback_skill, fingerprint tests; frontend/src/screens/skills/Skills.test.tsx (browse, import with preview, create, versions, update, promote, delete, help text, definition form) and help.test.tsx. The field is at the top level of the definition; task-51.1 moves it into the core.
- AC5: docs/design.md 13.7 and sections 7, 8, 9.5, 19; docs/api.md Skills; mise run check exit 0 (2025 passed, 4 skipped; frontend 341 passed; integration 43 + 10 passed). A later commit only added skill texts to help.test.tsx; vitest and eslint passed on it.
- Not done: no image build or smoke-app run after the Dockerfile change (git, ca-certificates).
- Known effect: a shared skill that the operator creates or imports later hides an agent skill with the same name for that agent.

Security review round 1: fixed findings 1-6 (tar.gz bounded gunzip and tar header limit, ASCII hosts, NAT64/6to4/IPv4-compatible/Teredo address handling, clean zip and YAML errors, source line first in the prompt block, skill text in skill.write approval requests). Commits decff0b, 0b8534a, 2be9c51, 772115a. Image build and mise run smoke-app passed (smoke test passed, exit 0); the image has git 2.47.3.

Security review finding 7: Git import reads at most 20 MiB of blob data (running total, too_large); the curl pin holds every checked address, IPv4 first (verified locally that git passes a comma list to libcurl and curl tries each address). Design doc claims on archive limits and the Git pin corrected. Commit 1096982. Final: git merge impl2 (already up to date); mise run check exit 0 (app 2050 passed, 4 skipped; frontend 341 passed; integration 43 + 10 passed). A first run had one timing failure in Markdown.test.tsx ('renders many backticks quickly', 754.9 ms > 750 ms) under parallel load; that file is not changed by this task, and the rerun passed. smoke-app passed again (46 PASS, exit 0).

Independent security review: one must-fix (tar.gz header memory bomb) and six optional findings, all fixed with tests. Merged into impl2 (fast-forward to bc7efe1, the commit whose mise check and smoke-app passed). Upgrade test on the latest real backup: migration 1310 applied, 38,982 rows unchanged, fk and integrity ok. Released in app 0.3.8.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the skill library (design section 13.7): SKILL.md parse in the Agent Skills format with limits, storage with versions (migration 1310), visibility through the owner chain with a lineage hook for sub-agents, operator create, edit, import from URL and Git with SSRF checks and archive limits, update, promote and delete, the skill tool group (skill.list, skill.load, skill.write; off by default), fallback skill references loaded into the base prompt with trust lines, the api/skills routes, a Skills screen and form controls with help text, and docs. Verified with new pytest and vitest suites and mise run check (exit 0).
<!-- SECTION:FINAL_SUMMARY:END -->
