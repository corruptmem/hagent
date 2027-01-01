---
id: TASK-312
title: 'Default agent: read the skills from disk, with no load_capability'
status: Done
assignee: []
created_date: '2027-01-01 01:23'
updated_date: '2027-01-01 02:11'
labels:
  - template
dependencies: []
priority: medium
ordinal: 574000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent loads a skill with the tool load_capability of Pydantic AI. The prompt can list the name, the description and the path of each skill, and the agent reads the file with its shell. That is one tool less, less code that depends on the library, and the same way for sub-agents and other programs. The operator chose this on 2027-01-01.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The prompt lists each skill that is on: name, description, path. The agent reads it with the shell, and the chat shows a step such as: Read the skill systemd-services
- [x] #2 load_capability, load_skill and list_skills are gone from the tools of the agent
- [x] #3 A skill that the operator switched off is not in the list, and the prompt says not to read it
- [x] #4 The list says which skills come from the operator or the template and count as instructions, and which come from another source and are only reference
- [x] #5 The prompt says to read a skill again when its text is no longer in the context
- [x] #6 A comparison with gpt-6-luna on the playground, before and after: the same tasks, how often the agent reads the right skill and follows it. The new way is not clearly worse
- [x] #7 A session with a history of the old way goes on
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The prompt lists each skill with name, description and path, and the agent reads it with the shell. load_capability, load_skill and list_skills are gone. The path holds a digest of the text and the trust, so a changed skill has another path. A comparison with gpt-6-luna: the right skill 22 of 24 before and 21 of 24 after, the rules 38 and 39 of 63. An independent review found 4 faults; all are fixed and looked at again. Landed as ce578ccd. Not live. Not checked: a real model with a skill of another source, a change of a skill during a real turn.
<!-- SECTION:FINAL_SUMMARY:END -->
