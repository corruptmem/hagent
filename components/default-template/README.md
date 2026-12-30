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
| `mise run image` | Builds `image/out/machine.tar.xz` and its SHA-256. |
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

hagent sets the name of the machine and its limits. The rest is free. This image
also has a link `/usr/local/bin/hagent-cli`, and runs the agent as
`agentd.service`.

## The agent in a machine

The machine owns its copy of the agent. `/srv/agent` is a git repository with one
commit, which names the release. The agent can change each file, and hagent never
changes them. So a new release changes only new machines.
`agentd/src/agent_cli/instructions.md` tells the agent how to change its program.

### The two programs

| Program | Work |
|---|---|
| `agentd` | The service of the machine. It starts the main session of the agent. |
| `agent-cli` | The whole agent: one process for one session. |

A **session** is one history with its turns. A **turn** is the work on one prompt or on
one inbox item. The service runs this command:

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
  `stdout` (the default), `operator`, or `inbox:NAME`. A failure goes to the same place.
  With `inbox:NAME`, the data of the new item have the mark `reply`: the session, the
  item, the turn and the state `done` or `failed`. An item with this mark never gets an
  automatic reply, so two agents do not answer each other for ever.
- **The main session is quiet.** With the inbox `default` and no `--default-reply`, the
  answer to a trigger or an event goes nowhere, and the agent writes to the chat with its
  tools. This is as before.
- **The end of an item.** The agent acks an item only after its answer is at its place.
  After a crash, the next start sends a finished answer again and calls no model.
- **Limits.** `--max-time` and `--max-requests` hold for each turn. `--max-cost` holds
  for the whole session, also after a restart. No model call starts past it, so the cost
  can pass it only by the calls that already run. A model with no known price gets no
  call when there is a cost limit.
- **Exit code.** 0: it worked. 1: the one turn failed, or nobody reads stdout. 2: a wrong
  command, or a session or an inbox that the process cannot use.

With `--json`, each line of stdout is one event:

| `type` | Fields |
|---|---|
| `session` | `name`, `folder`, `ephemeral` |
| `turn_started` | `turn`, `item`, `kind` |
| `tool_call`, `tool_result` | `id`, `name`, `arguments`; `id`, `name`, `ok`, `text`, and `file` for a large result |
| `message` | `text`: what the model wrote |
| `turn_finished` | `answer`, `destination`, `tokens`, `cost_usd` |
| `turn_failed` | `reason`, `answer`, `destination`, `tokens`, `cost_usd` |
| `error` | `reason`: a line of stdin that is no command |

Each line of stdin is `{"type": "prompt", "text": "..."}` or `{"type": "stop"}`. A stop
ends only the turn that runs.

### The files of the agent

Only root can open `/var/lib/agentd`. The files can hold private data of the home.

| Path | Content |
|---|---|
| `sessions/NAME/session.json` | The times, the tokens, the cost and the origin of the session. |
| `sessions/NAME/context.json` | The history that the next model call gets. A long one becomes a summary. |
| `sessions/NAME/turns/YYYY-MM/NNNN-ID/` | One folder for each turn. |
| `…/input.json`, `…/inputs/` | The item or the prompt as it came, its files, and a long text. |
| `…/turn.jsonl` | Each step of the turn. No program makes it shorter. |
| `…/outputs/` | Each result of a tool above 8 KB. The model gets the start, the end and the path. |
| `inboxes/NAME/` | The items that ended, and the answers that are not at their place yet. |

- One input has at most 25 MiB, one result 10 MiB, and the results of one turn 200 MiB.
  All turns have at most 1 GiB. Past it, the oldest results go first, and then the
  oldest turns with their inputs.
- A fork shares the files with its origin (hard links). The delete of the origin does not
  change the fork.
- A session with no use for 30 days goes. `main` never goes by itself.
- An older agent kept its history in `threads/chat.json`. The first start of this
  version moves it into the session `main`. A move that a stop cuts goes on at the next
  start.

This repository is public. Do not commit secrets, names, addresses or entity IDs
of a real home.

The [MIT licence](LICENSE) applies only to `components/default-template`.
