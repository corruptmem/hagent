---
id: TASK-298
title: >-
  Discovery for outside programs: llms.txt and Agent Skills at
  /.well-known/agent-skills
status: Done
assignee: []
created_date: '2026-12-31 13:35'
updated_date: '2026-12-31 15:25'
labels: []
dependencies: []
priority: medium
ordinal: 554000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A coding agent on another computer cannot find out by itself how to use hagent. hagent serves /llms.txt and skills with the Agent Skills Discovery format 0.2.0 (RFC 8615 well-known address, https://github.com/cloudflare/agent-skills-discovery-rfc). They explain how a program outside hagent connects, talks to agents, reads files and proposes changes with git. The user asked for it on 2026-12-31.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 GET and HEAD of /llms.txt give a file in the llms.txt format that explains hagent-remote, MCP and git, and links to each skill
- [x] #2 GET and HEAD of /.well-known/agent-skills/index.json give a valid 0.2.0 index: $schema, name, type, description, url and a digest that matches the served bytes of each skill
- [x] #3 The skills cover: connect and sign in, messages and files with hagent-remote or MCP, and changes to the code of an agent with git and proposals
- [x] #4 The routes need no session and show nothing of the installation (no agent, repository, person or setting). A test proves it. The other .well-known addresses keep their answers
- [x] #5 A test compares each command and option in the skills with the parser of hagent-remote, so that the text cannot become old
- [x] #6 An unknown skill gives 404, and the content types and the cache headers follow the specification
- [x] #7 A coding agent that knows only the address of a playground finds the skills and uses them to send a message and to propose a change
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
hagent serves /llms.txt and three skills in the format Agent Skills Discovery 0.2.0: hagent-connect, hagent-messages and hagent-changes. The routes are public and hold nothing of the installation. Two fresh coding agents with only the address and a token of a playground sent a message and proposed a change. A review by another company's model found 3 MUST and 3 SHOULD, all fixed. The same branch removes 11 tests that depend on the speed of the machine and makes 100 others independent of it (decision of the user). Landed as a6cfc27f. Not live yet. Not checked: MCP and the sign-in of a person by a fresh agent.
<!-- SECTION:FINAL_SUMMARY:END -->
