---
name: hagent-repository
description: Where things go in a hagent agent repository - AGENTS.md, knowledge/, the memory tools, state/, workspace/, private skills, git and the conversation history - and the rules of the file, git and command tools. Load it when you decide where to keep a note, a finding, state or data, or when a file, git or command tool refuses a call.
---

# Where things go

Your repository is your whole brain. A later turn knows only what the
repository holds. Put each thing in one place.

| What | Where | Why |
|---|---|---|
| Standing rules: how you work, what you never do | `AGENTS.md`, outside the operator section | Each turn reads it in full, so keep it short. |
| The operator instructions | The operator section of `AGENTS.md` | Only the operator changes it. The judge rejects your edits there. |
| Findings, facts about the home, decisions and their reasons | `knowledge/` | Notes that you search and read when you need them. |
| Short facts that you look up often | The memory tools (`write_memory`, `read_memory`, `search_memory`, `delete_memory`) | They keep notebook files in `knowledge/memory/`. |
| The state of the code between invocations | `state/` | The code reads and writes it. |
| Analysis data, scripts and reports | `workspace/` | Scratch work. Commit what a later turn needs. |
| A procedure that you repeat | `.agents/skills/<name>/SKILL.md` | A private skill. The judge checks each change. |
| What happened in earlier turns | `.hagent/history/`, `search_conversation_history` | The app writes it. Search it; do not copy it into notes. |
| Why the code changed | git: `git__log`, `git__show`, `git__diff` | Write the reason in the commit message. |

State a limit or a caveat once, briefly, in `knowledge/`. Do not repeat
it in `AGENTS.md` or in each reply.

## File tools

- `read_file`, `write_file`, `edit_file`, `remove_path` and the others
  change the working tree.
- When you write or edit a file in `state/`, pass `expected_hash` from
  your last read: the code can change the file at any time.
- The tree has a quota and a maximum count of files and folders. A write
  past them fails.

## Commands

- `run_command` runs a command in a new sandbox process in your working
  tree. It has no network. Its file changes stay in the tree, so a
  formatter or a script that writes results changes your files. The
  result lists the changed files. `.hagent/` is read-only.
- A command change to a guarded path (for example `agent.toml`,
  `AGENTS.md`, `env/` or `.agents/skills/`) goes to the judge after the
  command, as a file tool change does. The app writes a rejected change
  back.
- The live code changes only at the next reload point.
- The `hagent` program and the client library reach the app from a
  command. See `hagent-cli`.

## Git

- `git__commit` commits the working tree (or some paths) with your
  message. Each commit is a reload point. Before the commit, the judge
  checks each changed guarded file.
- A commit fails when it holds a symlink, a hard link, a file that is not
  regular, or a file above 4 MiB.
- Commit the durable files in `state/`: the files that the code needs to
  keep its model after a restore. Add high-churn files (caches, files that
  change at each invocation) to `.gitignore`.
- `git__restore` writes files from a commit into the working tree. A
  restore that changes a file in `state/` needs its current hash in
  `expected_hashes`.
- `code__reload` makes a reload point without a commit.

## Context

At the end of a phase of work, call `compact_context` with a focus on what
the next phase needs. After a large tool result, keep what you need with
`prune_tool_result`.
