# More than one sub-agent

## A helper that stays

Give a sub-agent an inbox. Then it stays, and each of its answers wakes you:

```sh
# Start a helper that waits for messages
tmux new-session -d -s helper 'agent-cli --new helper --inbox helper --default-reply inbox:default --max-cost 1 --max-time 1800; hagent-cli inbox add sub-agent "helper ended with exit status $?"'
# Ask it, now and later
hagent-cli inbox add ask 'Read /srv/jobs/helper/brief.md and do it.' --inbox helper
```

- Two agents can talk in this way: each one reads its own inbox and adds to the inbox of the
  other. Say in the brief who may write to whom, and how the talk ends. Else each answer
  causes the next one, and that costs money until a limit stops it.
- Only one program reads an inbox. Never start two agents with the same `--inbox`.
- A helper costs nothing while it waits, but it keeps its memory. Close it when you are done.

## Work for more than one

1. Split the work into parts that need nothing of each other. When you cannot, use one.
2. Give each one its own folder, for example `/srv/jobs/audit/a` and `/srv/jobs/audit/b`. Two
   sub-agents must not change the same files. For work on one repository, give each one a
   worktree: `git worktree add ../app-a -b part-a`.
3. Each one writes its result into its own folder. You read them and join them.
4. Start them so that only the last one wakes you:

```sh
# Start two sub-agents, and wake me one time when both ended
cd /srv/jobs/audit && cat > run.sh <<'END'
for part in a b; do
  (cd /srv/jobs/audit/$part && agent-cli --one --new audit-$part --prompt - --max-cost 0.30 --max-time 1200 < brief.md > result.md 2> log.txt; echo $? > status) &
done
wait
hagent-cli inbox add sub-agent "audit ended: a=$(cat a/status) b=$(cat b/status). Read /srv/jobs/audit/*/result.md"
END
tmux new-session -d -s audit 'cd /srv/jobs/audit && sh run.sh'
```

A session name is free one time only. For a second run, take new names, or `--continue`.

## A memory that they share

Files are the shared memory. These forms are safe:

- **One writer for each file.** All others only read it. This is the simplest form. Take it
  when you can.
- **A new state** in place of the old one: write it beside the old file, then `mv`. The
  reader never sees a half file.

```sh
# Write the new state in one step
jq '.done = true' state.json > state.json.new && mv state.json.new state.json
```

- **A log for all**: one JSON object on each line, only added and never changed. The lock
  keeps the lines whole:

```sh
# Add a fact to the shared log
jq -nc --arg from a --arg fact 'The pump has no log' '{$from, $fact}' | flock facts.lock tee -a facts.jsonl
# Read the facts of the others
jq -c 'select(.from != "a")' facts.jsonl
```

- **A list of work** that each one takes from. The lock makes sure that nobody takes a part
  twice:

```sh
# Take the first open part, and remove it from the list
flock todo.lock sh -c 'head -n 1 todo; sed -i 1d todo'
```

Put into each brief: the paths, who writes what, and these commands. A sub-agent does not
know this skill. To change one file together, let one agent change it, and let the others
write what they want into the log.

## Look after them

- `tmux ls` shows what runs, and `tmux capture-pane -p -t NAME | grep . | tail -20` the last
  screen.
- `hagent-cli self get` shows what is left of the budget.
- A sub-agent goes on when only your program starts again. A restart of the machine or of
  `agentd.service` ends it with no message. So write what runs into
  `/srv/jobs/README.md`, and look with `tmux ls` when you wait for long.
- At the end: read each result, close each session with `tmux kill-session -t NAME`, remove
  each worktree with `git worktree remove PATH`, and delete the folders that nobody needs.
