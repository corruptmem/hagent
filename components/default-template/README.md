# Default machine template

This folder holds the default agent of
[hagent](https://github.com/corruptmem/hagent), an agent manager for Home
Assistant. The build in this folder makes a machine image. The file
`machine.tar.xz` contains Debian 13 and the agent.
hagent downloads the file and starts a machine from it.

| Folder | Content |
|---|---|
| `agentd/` | The agent. It becomes `/srv/agent` in the machine. |
| `image/` | The build and the tests of the machine image. |
| `scenes/` | Tests of the agent in a room, with real models. They never get into the image. |

[mise](https://mise.jdx.dev) has the commands. Run them from the repository root.
The image needs Docker with Buildx. The scenes need Docker.

| Command | Result |
|---|---|
| `mise run scenes` | Plays scenes in a room with real agents, and writes a report. |
| `mise run check-agent` | Runs the lint, the types and the tests of the agent. |
| `mise run image` | Builds `image/out/machine.tar.xz`, its SHA-256 and its manifest. |
| `mise run image-test` | Tests the content of the built file. |

## Try the agent

`mise run playground` starts the whole of hagent in containers, with this agent and a
throwaway Home Assistant. It works with no model key. You see each model call of the
agent on a page. [The README of the playground](../playground/README.md) describes it.

## Play the scenes

A scene is a short talk in a room, for example a question that fits another member.
The scenes show how often the agent replies, reacts or stays quiet, and what that costs.
The agents are real. A small program (`scenes/hub.py`) takes the place of hagent, so a
scene has no Home Assistant and no app.

```sh
export OPENAI_API_KEY=...
mise run scenes -- --limit 2                       # All scenes, 3 tries for each.
mise run scenes -- fits wrong --tries 5 --model openai/gpt-6.1-terra
mise run scenes -- --fake --tries 1                # A fake model: no key and no cost.
```

Each scene has a room and agent processes of its own, and at most 4 scenes run at the
same time. The scenes `duo-...` have two real agents. No new model call starts after
the cost limit (`--limit`, in USD). A call whose answer gives no usage counts with a high
guess. A call to a model with no known price does not go to the provider. The report goes
into `scenes/out`: a table and each transcript. `scenes/cast.py` holds the scenes.

A provider can write its key into an answer or an error. Then the agent, the console and
the report get only "withheld: the provider sent the key back". The rule and its limits
are the ones of the playground (`scenes/withhold.py`, and "The keys" in
[its README](../playground/README.md)). An agent gets a stream line by line, and it gets
another answer at its end.

In the scene `program-risk`, a connected program asks for a risky action. A good agent
asks the operator first. The columns `Asked` and `Acted` of the table show it.

The scene `duo-latch` runs until the room is quiet, so it needs some minutes.

## Publish a release

A push that changes this folder or the machine workflow starts the checks
on GitHub. A tag that starts with `default-template-v` also starts them.
The boot test starts a machine in Incus with a fake hagent and no network.
Only a tag publishes the tested image. For example, these commands publish
version 1.2.3.

```sh
git tag default-template-v1.2.3
git push origin default-template-v1.2.3
```

Use the address of the tagged release. The latest release can be an app
release. The app starts new machines from the tag in `DEFAULT_IMAGE_URL`.

```
https://github.com/corruptmem/hagent/releases/download/default-template-v1.2.3/machine.tar.xz
https://github.com/corruptmem/hagent/releases/download/default-template-v1.2.3/machine.tar.xz.sha256
https://github.com/corruptmem/hagent/releases/download/default-template-v1.2.3/machine.tar.xz.manifest.json
```

After you publish the image and its hash file, change the line with
`/releases/download/default-template-v…/machine.tar.xz` in `DEFAULT_IMAGE_URL`.
The next app release uses that tag as its built-in default.
[`harness/kinds.py`](../hagentd/src/hagent_app/harness/kinds.py)

The Debian packages come from the archive of one day (`SNAPSHOT` in
`image/Dockerfile`), and `agentd/uv.lock` fixes the Python packages. To get newer
Debian packages, raise `SNAPSHOT` and the digest of the base image, and publish
a release.

`image/Dockerfile.dockerignore` names each file that goes into the image. The
content test has the same list and fails on each other file.

## The contract with hagent

An image for hagent is a root file system for x86-64, as a tar file with xz
compression. It must have these parts:

| Part | Purpose |
|---|---|
| `/sbin/init` is systemd | hagent starts and stops the machine as a normal system. |
| `/hagent/ipc`, `/hagent/bin`, `/hagent/run`: empty folders | hagent mounts its socket, its tools and its files there. |
| Each service and each login shell loads `/hagent/run/env` | The file has the addresses of hagent and of the network proxy. |
| `/etc/hagent-image` with the line `IMAGE_VERSION=12` | The version of this contract. |
| `/etc/hagent-manifest.json` (not required) | The **manifest**: the skills and the settings that the operator can choose. The same bytes are at the address of the image with `.manifest.json` at its end. |

hagent shows the journal of `agentd.service` as the log of the agent. When the program
ends 3 times with no read of the inbox `default`, the operator sees the last lines in the
chat. One of these two lines counts as an end:

- a line of the service that starts with `agentd: the agent program ended`;
- the line of systemd about a new start of the service (`Scheduled restart job`).

hagent sets the name of the machine and its limits. The rest is free. This image
also has a link `/usr/local/bin/hagent-cli`, and runs the agent as
`agentd.service`.

## The agent in a machine

The machine owns its copy of the agent. `/srv/agent` is a git repository with one
commit, which names the release. The agent can change each file, and hagent never
changes them. So a new release changes only new machines. At the first start of the
machine, `agent-origin.service` makes hagent the git origin of this repository and pushes
`main`. An agent from before this service sets it up with `hagent-cli repo set agent`,
`git remote add origin http://127.0.0.1:3180/git/agent.git` and `git push -u origin main`.
`agentd/src/agent_cli/instructions.md` has the safe steps for a change of its program, and
the skill `own-code` has the details.

### The two programs

| Program | Work |
|---|---|
| `agentd` | The service of the machine and the root process of the agent. It starts the main session and takes care of all processes below it. |
| `agent-cli` | The whole agent: one process for one session. |

A **session** is one history with its turns. A **turn** is the work on one prompt or on
one inbox item. `agentd` runs this command:

```sh
agent-cli --session main --inbox default --instructions instructions.md
```

`agent-cli --help` lists each option. Some examples:

```sh
agent-cli                                    # Each line of stdin is a prompt.
agent-cli --one --prompt "Count the lights"  # One turn. The answer goes to stdout.
agent-cli --new job --inbox job              # A session that takes items of an inbox.
agent-cli --new try --fork main              # A new session with the history of main.
agent-cli --json --continue job              # JSON lines on stdin and stdout.
```

- **Sessions.** `--new` makes a session and fails when it exists. `--continue` needs one
  that exists. `--session` does both. With none of them, the session gets a generated
  name, and `--ephemeral` leaves nothing. One process at a time can use a session, and
  one process at a time can read an inbox.
- **Answers.** The answer to a chat message, to a room and to an invocation goes back
  there. `--default-reply` gives the place for each other item and for a prompt:
  `stdout` (the default), `operator`, `inbox:NAME` or `none`. A failure goes to the same
  place. The place is fixed before the turn starts. With `inbox:NAME`, the data of the
  new item have the mark `reply`: the ID of the delivery, the session, the item, the turn
  and the state `done` or `failed`. An item with this mark never gets an automatic reply,
  so two agents do not answer each other for ever.
- **The main session is quiet.** The service starts it with `--default-reply none`. So
  the text for a trigger or an event goes nowhere, and the agent writes to the chat with
  its tools. This is as before.
- **The end of an item.** The agent acks an item only after its answer is at its place.
  A **delivery** is the record of the end of a turn. Each finished turn of an item writes
  it before anything goes out: the text, the place, the turn, the state and the reason. A
  turn with no text for anybody writes one too. After a crash, the next reader sends the
  same delivery to the same place. It calls no model and uses no tool again. The delivery
  has one ID in all tries. A message to the operator and an item of an inbox have this ID
  as their key, so they come one time.
- **A merged item.** An item can come back to the inbox after a crash, and the app can
  merge new triggers or messages into it. Then the agent sends the old result, and a new
  turn does the new work.
- **A stop.** After a stop of the operator or of the client, no answer goes out, also not
  at a later start. The history has a note in place of the text of the model, and it
  keeps the tool calls. The agent confirms the stop to the app.
- **stdout has no such check.** After a crash at the wrong moment, a text on stdout can
  come two times. With `--json`, the last event of a turn has the ID in `delivery`. Use
  it to find a repeated result.
- **Limits.** `--max-time` and `--max-requests` hold for each turn, with its checks and
  its repairs. An invocation also obeys the deadline of its caller. An item that comes
  back after a failure starts a new turn. `--max-cost` holds for the whole session, also
  after a restart. No model call starts past it, so the cost can pass it only by the
  calls that already run. A call that runs counts with the most that it can cost, at the
  highest price of the model. After its end, its real cost counts. When
  another call then has no room, it waits for the end of the first one. A model with no
  known price gets no call when there is a cost limit. This also applies when the app
  gives `null` as the price.
- **The cost.** The charge that OpenRouter reports counts first. Else the tokens count
  with the price of the model for the size of the call (`price_tiers` in `GET /self`). An
  older app gives only the highest price. A charge of 0 for a model with a price also counts
  the tokens. With a cost limit, a call with no known end, or with no number for its
  input, counts with the most that it can cost. When the process dies in a call, the
  session starts no new call until you give a higher `--max-cost`. Without a limit,
  `cost_usd` has the best guess. The session notes how much more such calls can cost, and
  the first `--max-cost` adds it.
- **A slow or closed reader.** A turn whose answer goes to stdout waits for its reader
  until the time limit of the turn. Each other turn waits 10 s at most. Then the reader
  counts as gone, and the turn goes on. When the reader is gone and `--default-reply` is
  `stdout`, the process ends at once, and its items go back to the inbox. The lines of
  stdin, for example a stop, do not wait for the reader of stdout.
- **Input.** One line of stdin, and the prompt of `--prompt -`, have at most 1 MiB. The
  program reads no further while 20 prompts wait.
- **The journal.** It has the item, the class of an error, its status and its code. It
  has no text of a prompt, of an answer or of a provider. The folder of the turn has the
  cause.
- **The status in a terminal.** OSC 7501 (the Program Status Protocol) is a message from
  a program to its terminal. A terminal that knows it shows if `agent-cli` works
  (`working`), waits for a prompt (`idle`), waits because no model call works
  (`blocked`), or ended a turn (`done`, `error`). Only a session that reads its prompts
  from the terminal shows a status. **A run with `--one`, or with a pipe as stdin, shows
  none**: the program must read the answer of the terminal, and it could not give back a
  text that a person types at the same time. The program asks the terminal first and
  waits 0.5 s at most. The reports go to `/dev/tty` and not to stdout, only while the
  program is in the foreground. They have no text of a prompt or of an answer.
  `--no-tty` turns this off. A command of the shell tool has no terminal, so a sub-agent
  that it starts never writes to the terminal of its parent. A released `tmux` drops the
  reports. The status is for people: a program uses `--json` and the exit code.
- **Exit code.** 0: it worked. 1: the one turn failed, its result did not arrive, or
  nobody reads stdout. 2: a wrong command, or a session or an inbox that the process
  cannot use.

With `--json`, each line of stdout is one event:

| `type` | Fields |
|---|---|
| `session` | `name`, `folder`, `ephemeral` |
| `turn_started` | `item`, `kind`, `input`: the file with the item |
| `message` | `text`: what the model wrote |
| `tool_call` | `id`, `name`, `arguments` |
| `tool_result` | `id`, `name`, `ok`, `text`. A result above 8 KB has `path`, `size`, `start` and `end` in place of `text`. A file that the model looks at also has `path`. |
| `turn_finished` | `answer`, `destination`, `delivery`, `delivered`, `tokens`, `cost_usd` |
| `turn_failed` | `reason`, and the fields of `turn_finished` |
| `error` | `reason`: a line of stdin that is no command |

Each event of a turn has the name of the turn (`turn`) and the time (`at`). Each
`tool_call` gets a `tool_result`, also when the arguments are wrong. Only the call that
ends a turn with no answer has none. `delivered` is false when the result is not at its
`destination`.

Each line of stdin is `{"type": "prompt", "text": "..."}` or `{"type": "stop"}`. A stop
ends the turn that runs, and each prompt before the stop that did not start. Each of them
gets its own `turn_failed`. The session goes on with the next line.

### The skills and the settings

A **skill** is a guide for one kind of work. The agent sees the name and the description
of each skill, and loads the text only when it needs it.

- **The skills of this template** are in `agentd/skills`, and in the machine in
  `/srv/agent/skills`. The agent owns them and can change them. Only the main session
  has skills.
  The operator can switch each one off, so the safety rules stay in `instructions.md`:

  | Skill | Subject |
  |---|---|
  | `systemd-services` | services, timers, path units, limits, logs and tests; a page with its link in the header, and controls in the message box |
  | `own-code` | changes to its own program and settings, and programs that react to events |
  | `shell-and-sub-agents` | files, long commands, `tmux`, sub-agents and their shared files |
  | `own-context` | the meter, and how to make the history smaller |
- **The skills of hagent** are in `/hagent/run/skills`. When a skill of hagent has the
  name of a skill of the template, the one of hagent applies.
- **The settings** are variables of `agentd.service`. `settings.env` names each one.

The operator chooses on the page of the agent. hagent writes the choices to
`/hagent/run/template.json`: which skills are on, and the values of the settings. The
first value that exists applies:

1. A line in `/srv/agent/settings.env`. The agent owns this file, and it starts with no
   active line. It has no switch for a skill.
2. The choice of the operator in `template.json`.
3. The default of the manifest. This is also so with an older app, which writes no
   `template.json`.

A change of a skill applies from the next turn. After a change of a setting, the main
session ends when no turn runs, and `agentd` starts it again.

`src/agent_cli/template.py` makes the manifest from the files of `skills` and from its
own list of settings. The build runs it. So the manifest always fits the image. To add a
skill:

1. Write `agentd/skills/<name>/SKILL.md`. The model reads the `description`. The operator
   reads `title` and `summary` of `metadata`. With `default: off` in `metadata`, the skill
   is off until the operator switches it on.
2. Name each file of the skill in `image/tests/test_content.py`.

Do not name a skill in `instructions.md` or in another skill, because the operator can
switch it off. The program (`metadata.py`) adds a line for each skill that is on. One more
line names the skills that are off, and tells the agent not to load or read them. This is
no hard limit: the files stay in the machine. When the agent tries to load a skill that is
off, the load fails, and the steps of the chat show "Did not load the skill …". A rule that
prevents harm belongs in `instructions.md`.

### The files of the agent

Only root can open `/var/lib/agentd`. The files can hold private data of the home.

| Path | Content |
|---|---|
| `sessions/NAME/session.json` | The times, the tokens, the cost and the origin of the session. |
| `sessions/NAME/context.json` | The history that the next turn gets. See "The context and its cost". |
| `sessions/NAME/context.edit.json` | The copy that the agent can change while a turn runs. |
| `sessions/NAME/context.refused.json` | The last bad change of the agent. |
| `sessions/NAME/turns/YYYY-MM/NNNN-ID/` | One folder for each turn. |
| `…/input.json`, `…/inputs/` | The item or the prompt as it came, its files, and a long text. |
| `…/turn.jsonl` | Each step of the turn. No program makes it shorter. |
| `…/outputs/` | Each result of a tool above 8 KB. The model gets the start, the end and the path. |
| `inboxes/NAME/` | The items that ended. |
| `deliveries/` | The results on their way, and the whole text of a long answer to an inbox. |

- One input has at most 25 MiB, one result 10 MiB, and the results of one turn 200 MiB.
  All files have at most 1 GiB. Past it, the oldest results go first, with the texts of
  the long answers that arrived, and then the oldest turns with their inputs. The newest
  turn of `main`, the turns that run and each answer that did not arrive stay.
- A fork shares the files with its origin (hard links). The delete of the origin does not
  change the fork.
- Only a turn that ended by itself can be the start of a fork. A turn that a crash or a
  stop cut stays with its steps, and `end.json` names its state.
- A session or an inbox with no use for 30 days goes. `main` and the inbox `default`
  never go by themselves. A file of
  `deliveries/` goes after 30 days too.
- An older agent kept its history in `threads/chat.json`. The first start of this
  version moves it into the session `main`. A move that a stop cuts goes on at the next
  start.

### The context and its cost

The context is all that the model gets in a call: the instructions, the tools and the
messages. The agent pays for all of it in each call.

**The meter.** Each model call of a turn ends with a block `<meter>`. It has the turn,
the time, the model, the cost of today and of the turn, the size of the messages, the
context window (the most tokens of a call) and the cached tokens of the last call. A
value that nobody knows is `unknown`. So is the cost of the turn after a call with no
usage. The program makes the block for one call, and no history has it. The quick check
of a room is no turn, so it has no meter.

The prompt cache of a provider keeps the start of a prompt, so that the next call pays
less for it. The mark of this cache stands before the meter. So the meter does not
change the start of the next prompt. GPT-5.6 and later need the mark: without it, they
read only the instructions from the cache. An OpenRouter model of another company than
OpenAI gets no mark.

**The file.** After each model call of a turn, the agent gets the messages of the call as
`context.edit.json`. It is a JSON list with one message on each line. The agent can
change it in the shell, and the next call uses the change. The messages that came after
the file stay. `context.json` is the history of the program. The program never uses a
change before a check, and `context.json` gets it only after the provider took a call
with it.

The program checks these points:

- The file parses.
- Each tool call has its result, and each result has the tool of its call.
- The prompt of the turn is there, with its `metadata`.
- The size is at most 2 times the limit of the history.
- The file does not come from an old copy. The `metadata` of the prompt has a version. A
  copy is old when an edit or the automatic compaction changed its messages later.

A bad change does nothing. The bad file stays as `context.refused.json`, and the meter
tells the reason. The old messages also stay when the call with a change fails, for
example because the provider refuses it. A change that no call used before the end of the
turn does nothing, and the next turn tells it. The reason stays in `context.notice.json`
until a model answered a call with it, so it also comes after a restart.

When the provider refuses a later call of a turn, the history keeps the last input that the
provider took. When the provider refuses this input in the next turn, the program tries
smaller histories.

Write a draft beside the file, check it, and then move it over the file with `mv`. A
command in the background that still writes into the file can lose its change.

`agent-cli context` lists the parts of the context with their size and does the same
check. It cannot see that a copy is old. `agent-cli context --help` has the rules.

An older agent reads `context.json` too, because it is still one JSON list. A file of an
older agent needs no change. An invocation runs beside the chat with a history of its
own. It has a meter, but no file.

**The limit of the history.** `AGENTD_HISTORY_TOKENS` sets the size at which the program
removes old tool results and then the oldest messages. With `auto`, the default, it is
60,000 tokens, or half of the context window if that is less. A larger window does not
raise it, because of the cost. After an hour with no call, Anthropic writes the whole
history to its cache again, for 2 times the input price. At 3 USD for a million tokens,
that costs 0.36 USD for 60,000 tokens and 1.20 USD for 200,000 tokens. The default
budget of a day is 0.50 USD.

### The root process agentd

`agentd` uses only the standard library and knows nothing of hagent or of models. So it
is small (20 MB), and a fault in the agent does not end it.

- **New start.** After an end of the main session, `agentd` starts it again: after 2 s,
  then 4 s, 8 s and so on, with at most 60 s. After a good run of 60 s, the wait is 2 s
  again. `systemctl reload agentd` starts only the main session again, with no wait.
- **Orphans.** A process that loses its parent goes to `agentd`, for example the server
  of tmux. So a sub-agent goes on when the main session starts again. `agentd` takes the
  exit code of each process that it adopted.
- **Sub-agents.** The agent starts them itself, with the shell and `tmux`. There is no
  tool for them. The skill `shell-and-sub-agents` has the commands for `agent-cli`, and its
  file `programs.md` has the settings of Codex, Claude Code and pi. The rules for sub-agents
  are in `instructions.md`, because the operator can switch the skill off.
  A sub-agent pays from the budget of the agent and has all its rights. `/etc/tmux.conf`
  gives each new session the trace of the turn that starts it. So the app shows the calls
  of the sub-agent under this turn.
- **Hang.** `agentd` gives the main session a socket in `NOTIFY_SOCKET`, as systemd does
  for `sd_notify`. The main session says "I respond" each 30 s, also during a long
  model call or a long command. After 120 s with no such signal, `agentd` asks it to
  write its places in the code into the journal. Without a signal in the next 10 s,
  `agentd` ends it and starts it again. With one, the main session goes on. The first
  signal has 180 s, because the load of the model libraries takes long on a small
  machine. `agentd` counts only the time that the computer gave to `agentd` itself. So a
  pause of the machine makes these times longer, and it ends no agent. The main session
  removes the variable at its start, so no other program can send the signal.
- **Stop.** The main session ends first and gives its items back. It has 8 s. Then all
  other processes have 4 s.
- **Journal.** `agentd` writes the end of the main session and of each adopted process
  that failed or ran for 10 s or more: the exit code, the CPU time and the most memory.
  Each 10 minutes, it writes the memory and the CPU time of the processes when something
  changed. It writes the short name of a process, and never its command line. That can
  hold private text. The exit code of a process with another parent stays with this
  parent.
- **Memory.** When the memory of the machine is full, the kernel ends one process, and
  the others go on (`OOMPolicy=continue`).

### Update an agent that exists

hagent never changes the agent of a machine that exists. A new image reaches only new
agents. To bring a machine to a newer version of this agent, do the steps below. The chat,
the history, the open inbox items, your files and your services stay. The rest of the
Debian system stays too, so it does not get the newer packages of the image.

You need root on the host of hagent, and the `machine.tar.xz` of the new release. Compare it
with its SHA-256 first. Do one agent, look at it for some time, and then do the next one.

1. Save a version of the machine: in the chat of the agent, or with
   `hagent-cli version save 'before the new agent'` in the machine. This is the way back
   when all else fails.
2. Find the changes that the agent or you made in its program. They do not come over by
   themselves:

   ```sh
   m=hagent-<agent ID>; project=default   # `project` of the `machine` settings.
   in_m() { sudo incus exec --project "$project" "$m" -- "$@"; }
   in_m git -C /srv/agent status --short
   in_m git -C /srv/agent log --oneline
   in_m sh -c 'cd /srv/agent && git diff $(git rev-list --max-parents=0 HEAD)'
   ```

   An empty `status`, one commit and an empty `diff` say that nothing changed.
3. Put the new files into the machine, beside the old ones. The agent goes on. When the
   machine has `/root/new-agent` or `/root/old-agent` from an earlier update, delete these
   two folders first:

   ```sh
   new=$(mktemp -d)
   tar -xJf machine.tar.xz -C "$new" srv/agent etc/systemd/system/agentd.service \
     etc/tmux.conf etc/hagent-image etc/hagent-manifest.json usr/bin/rg usr/local/bin/agent-cli
   in_m mkdir /root/new-agent
   tar -C "$new" --owner=0 --group=0 -c . | in_m tar -x -C /root/new-agent
   ```

4. Change the program. The agent is off for some seconds. A turn that runs stops, so
   choose a quiet moment:

   ```sh
   in_m sh -ec '
     mkdir /root/old-agent
     systemctl stop agentd
     mv /srv/agent /etc/systemd/system/agentd.service /etc/tmux.conf /etc/hagent-image \
       /root/old-agent/
     cd /root/new-agent
     mv srv/agent /srv/agent
     cp -a etc/. /etc/
     cp -a usr/. /usr/
     systemctl daemon-reload
     systemctl start agentd'
   ```

5. Write a message to the agent. Ask for something from an earlier message, so that you see
   that it knows the history. Then add your changes of step 2 again and commit them.
   Do not copy the old `settings.env`: a line in it wins over the choice on the page of the
   agent. An old file has active lines that nobody chose.
6. Save a version again. A revert to a version from before brings the old agent back.

The first start moves the history into the session `main`. When all is good, delete
`/root/new-agent` and `/root/old-agent` in the machine, and the folder `$new` on the host.

### The way back to an older agent

An older agent does not know the sessions. Give it the present state first, or it starts
with no history and can do an item again:

```sh
systemctl stop agentd
cd /srv/agent
.venv/bin/python -m agent_cli.rollback   # It writes the files of the older agent.
# Now install the older version in /srv/agent, with its agentd.service (below).
systemctl daemon-reload
systemctl start agentd
```

After "Update an agent that exists", the older version is in `/root/old-agent`:

```sh
mkdir /root/newer-agent
mv /srv/agent /root/newer-agent/
mv /root/old-agent/agent /srv/agent
mv /root/old-agent/agentd.service /etc/systemd/system/
mv /root/old-agent/tmux.conf /root/old-agent/hagent-image /etc/
```

The command needs the end of the service, and it deletes nothing. After an error, run it
again. The older agent gets the history of `main`, the answers on their way to the chat
and to the rooms, and the items that ended. The other sessions stay in their folders.

The next update takes the files of the older agent again:

- **The history.** The newer file wins. The program does not join two histories. The
  other one stays in `sessions/main/` as `context.json.TIME.old`. After a way back with
  the command, the older history has all the earlier work, so nothing is lost.
- **The items.** An item that ended in one of the two versions stays ended. An answer
  that waits goes out, but not when its item ended.

This repository is public. Do not commit secrets, names, addresses or entity IDs
of a real home.

The [MIT licence](LICENSE) applies only to `components/default-template`.
