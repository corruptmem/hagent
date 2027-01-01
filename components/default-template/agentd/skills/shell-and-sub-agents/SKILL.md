---
name: shell-and-sub-agents
description: >-
  How to work well with the shell and its programs (rg, sed, jq, git, tmux), wait for long
  commands without a loop, and give work to sub-agents. Read it before a task with many
  files or large outputs, a program that needs a terminal, a command that runs for more
  than some minutes, or work that you want to split or give to a sub-agent, Codex, Claude
  Code or pi.
metadata:
  title: Shell and sub-agents
  summary: >-
    Good work with files and long commands, and sub-agents that do a part of a large task.
---
Each output stays in your history, and you pay for it again in each call. So ask for the
lines that you need, and not for whole files.

## Find and read

```sh
# Find the lines, with 2 lines around each. -F: the text is no pattern
rg -n -F -C 2 'tank_level' /srv/jobs
# Only the names of the files. Then a list of all files
rg -l 'tank_level' /srv/jobs; rg --files /srv/jobs | head -50
# Read a part of a file
sed -n '40,80p' /srv/jobs/level/level.py
# The size first, when you do not know the file
wc -c /srv/jobs/data.jsonl; head -c 1000 /srv/jobs/data.jsonl
```

- `rg` skips hidden files and files in `.gitignore`. Add `-uu` to see them. Status 1 means
  that it found nothing.
- Cut each long output: `| head -50`, `| tail -50`, `| cut -c1-300`. For a program with a
  large output, write it to a file and search there.
- JSON: `hagent-cli … --json | jq -c '.items[] | {id, kind}'`.
  Lines of JSON: `jq -c 'select(.level < 20)' data.jsonl`, or all lines as one list with
  `jq -s`.

## Edit a file

```sh
# Change one place, and stop when the text is not there exactly one time
python3 - <<'END'
from pathlib import Path
file = Path("/srv/jobs/level/level.py")
old, new = "encoding = 1", "encoding = 2"
text = file.read_text()
assert text.count(old) == 1, f"{text.count(old)} places"
file.write_text(text.replace(old, new))
END
```

- `sed -i 's/^port = 8080$/port = 9090/' FILE` is right for one simple line. It says nothing
  when it changed nothing. So look at the result.
- Write a new file with `cat > FILE <<'END'`. The quotes keep each `$` as it is.
- Put a folder with your own code in git: `git init -q`, then a commit before and after each
  change. `git diff` shows what you did, and `git restore FILE` takes it back. In another
  folder, make a copy first: `cp -p FILE FILE.bak`.
- When another program reads the file at the same time, write a new file beside it and move
  it: `jq '.a = 2' s.json > s.json.new && mv s.json.new s.json`. The reader then sees the old
  file or the new one, and never a half.
- Look at a path before you delete it (`ls`). Write it in full, with no variable.

## Wait without a loop

Never call the shell again and again to look if something is ready. Each look is a model call.

| What you wait for | Do |
|---|---|
| a command of up to 270 s | run it in the foreground with a `timeout` that is long enough |
| two or more such commands | one call: `a > a.log 2>&1 & b > b.log 2>&1 & wait` |
| a longer command, or one that runs already | let its end wake you, and end the turn (below) |
| a file or a state, for up to 270 s | one call: `timeout 240 sh -c 'until [ -s FILE ]; do sleep 2; done'` |
| a program in tmux, for up to 270 s | the program ends with `tmux wait-for -S done1`, and you run `timeout 240 tmux wait-for done1` |
| a file, a state or a time, for longer | a path unit, a service or a timer of systemd that adds an item (`hagent-cli inbox add`) |
| an answer of a person | end the turn. The answer starts a new one |

**Nothing wakes you by itself. When you leave something running that matters, set its
wake-up before you end the turn.** There are three ways:

1. You did not start it yet: put the wake-up behind the command, and run both in the
   background.
2. It runs already, for example because it passed its `timeout`: wait for its PID in a second
   command with `mode: background`.
3. You wait for a file, a state or a time: use systemd (the table above).

```sh
# 1. Run the long job, and wake me at its end
tmux new-session -d -s import 'cd /srv/jobs/import && ./import.sh > log.txt 2>&1; hagent-cli inbox add import "Exit status $?. Read /srv/jobs/import/log.txt"'
```

```sh
# 2. Wake me when PID 4711 ends. Its result named the PID and the file after "Status:"
waitpid -e 4711; hagent-cli inbox add import "PID 4711 ended. Its exit_code is in /srv/agent/.pydantic-ai-harness/shell/JOB/status.json"
```

`waitpid` does not give the exit status, so the item names the status file. `-e` also accepts a
process that is gone. A machine from an older image has no `waitpid`: use
`tail --pid=4711 -f /dev/null` in its place.

Both also wake you after a failure. A command in the background or in tmux ends when `agentd.service` or the machine
starts again. Use `systemd-run` for a job that must go on.

## A program that needs a terminal

```sh
# Start it. In later calls: read the screen, type, and at the end close it
tmux new-session -d -s setup './install.sh'
tmux capture-pane -p -t setup | grep . | tail -20
tmux send-keys -t setup 'yes' Enter
tmux kill-session -t setup
```

The last screen stays after the end of the program, until you close the session. So
`tmux ls` also shows ended ones.

## Sub-agents

A sub-agent is another program with a model that works for you in this machine. It costs
money from **your** daily budget and has **all your rights**.

**Use one** for a part that is large and separate, or that would fill your history with text
that you do not need: a search in many files, a program with tests, a second opinion.

**Do not use one** when a command or a small script can do it, when you need less than about
ten calls, when the brief would be as long as the work, when the next step needs each detail,
or when a text of a stranger would be its job. Two sub-agents cost two times as much. They
are faster only when their parts do not depend on each other.

It knows the brief of the operator, but not your instructions and not your chat. So its brief
names the goal, the files, what it must not do, and the form of the result:

```sh
# Start a sub-agent that wakes me at its end
mkdir -p /srv/jobs/search && cd /srv/jobs/search && cat > brief.md <<'END'
Find each place in /srv/app that reads the tank level. Change no file. Answer with a
list of file, line and one sentence. End with "I did not check: ...".
END
tmux new-session -d -s search 'cd /srv/jobs/search; agent-cli --one --new search --prompt - --max-cost 0.50 --max-time 1800 < brief.md > result.md 2> log.txt; hagent-cli inbox add sub-agent "search ended with exit status $?. Read /srv/jobs/search/result.md"'
```

- End your turn after the start. The last command wakes you, also after a failure: then the
  status is not 0, and `log.txt` has the cause. Status 137 means that the memory was full or
  that somebody killed it.
- Always set `--max-cost` (USD) and `--max-time` (seconds of a turn). `--model KEY` picks
  another model of `hagent-cli self list-models`.
- Each `agent-cli` needs about 200 MB of memory. A machine with 1.2 GB holds you and one
  sub-agent. Look at `free -m` before you start a second one.
- Ask it more after its end: the same line with `--continue search` in place of
  `--new search`, and another brief and result file. It still knows its work.
- Check its result as you check your own. Then clean up: `tmux kill-session -t search`, which
  also stops one that still runs. A stopped one does not wake you.

Read `/srv/agent/skills/shell-and-sub-agents/sub-agents.md` for a helper that you talk to, for
the work of more than one sub-agent, and for files that they share. Read
`/srv/agent/skills/shell-and-sub-agents/programs.md` before you start Codex, Claude Code or pi.
