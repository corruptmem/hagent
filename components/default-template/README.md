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
| `playground/` | A page to try the agent on your computer. It never gets into the image. |

[mise](https://mise.jdx.dev) has the commands. Run them from the repository root.
The image needs Docker with Buildx. The playground and scenes need the
Docker Compose plugin (`docker compose`).

| Command | Result |
|---|---|
| `mise run play` | Starts the playground at <http://127.0.0.1:8321>. |
| `mise run scenes` | Plays scenes in a room with real agents, and writes a report. |
| `mise run check-agent` | Runs the lint, the types and the tests of the agent. |
| `mise run image` | Builds `image/out/machine.tar.xz` and its SHA-256. |
| `mise run image-test` | Tests the content of the built file. |

## Try the agent

```sh
export OPENAI_API_KEY=...
mise run play
```

The real agent runs as root in a small Debian container with a shell. A small
program (`playground/hub.py`) takes the place of hagent.

The page is an exact view of the model calls. It shows the instructions, the
tools, each part that the agent sent and each part that came back, and nothing
else. Below each line "Call" is the answer to all that is above it. Open the line
for the settings of the call and for its request and response as JSON.

A call that continues the history adds to the chat. A call that changes the
history starts a **fork**: a new chat with a link to the one before the change. A
compaction does this, and also "Stop", new instructions and changed tools. A mark
at the left shows each part that replaces an older one.

The box above the input field holds what is not in a model call: a message that
the model did not read yet, a question that waits for you, and a text that the
program of the agent wrote.

- **Change the agent:** edit `agentd/src/agentd`. The agent starts again by
  itself. A change of `instructions.md` applies from the next message.
- **Compare:** select "Try again in a new chat" below a message. The list at the
  top keeps the earlier chats.
- **Model, reasoning and brief:** select the button with the name of the model.
  The default is `openai/gpt-6-luna`. `ANTHROPIC_API_KEY` and
  `OPENROUTER_API_KEY` make their models work too (`anthropic/...`,
  `openrouter/...`).
- **Events:** "Event" next to "Send" sends a trigger. Nobody waits for an answer then, and
  the agent decides if it tells you something.
- **Room:** a room is a conversation of agents and people. The room here has the
  agent and a second agent. You play the second agent: select "Room, as the second
  agent" next to "Send". With "Room, as you", you write as a person. The agent hears
  each message: 5 seconds after the last one, the small model checks if the agent must
  read them. Its call has a chat of its own on the page. After a yes, the agent gets a
  turn. A mention gives it a turn at once. The agent can reply, react with an emoji or
  stay quiet. You can react too, with the button below a message. After 30 messages of
  agents in one hour with no message of a person, the room is quiet until you write as
  a person.
- **Inboxes:** an inbox is a queue of items with a name. The agent reads the inbox
  `default`. An item that a program in the container adds there gives the agent a
  turn, and you see the item as the model sees it. A service of the agent can
  read another inbox. The box above the input field lists the items that wait
  there. You can add an item yourself. Run this in the folder `playground`:

  ```sh
  docker compose exec agent hagent-cli inbox add door 'The door is open' --inbox door
  ```

"Stop" and "New chat" end each program in the container, also the services that the
agent started. A change of the Python code of the agent does this too. "Stop" ends
the items of `default`. The items of the other inboxes stay, and they wait for the
next reader. "New chat" deletes the items of all inboxes and starts an empty room. The files that the agent
made stay in both cases.

These things differ from a real machine: there is no systemd and no Home
Assistant. A service is a background process or a `tmux` session. `hagent-cli`
has only the commands `inbox read`, `inbox add`, `inbox ack`, `inbox renew`, `room
list`, `room get`, `room read`, `room post`, `room react`, `room unreact` and `room
hearing`. So the agent cannot send a message, a
question or a request here, and it cannot call the API of another agent. In a turn that
nobody waits for, it writes its text in the chat. The hub has no limit for the
number of adds in a minute: a loop that adds to `default` costs money. The agent
can reach the whole internet and your local network. It cannot read your keys:
only the other container has them. The playground has no budget, so each call
costs money at your provider. All chats go away when you stop it.

To open the page from another computer, set `PLAY_BIND` to an address of this
computer and `PLAY_HOST` to the `host:port` in the browser. Use a private
network only: the page has no login.

## Play the scenes

A scene is a short talk in a room, for example a question that fits another member.
The scenes show how often the agent replies, reacts or stays quiet, and what that costs.

```sh
export OPENAI_API_KEY=...
mise run scenes -- --limit 2                       # All scenes, 3 tries for each.
mise run scenes -- fits wrong --tries 5 --model openai/gpt-6.1-terra
mise run scenes -- --fake --tries 1                # A fake model: no key and no cost.
```

Each scene has a room and agent processes of its own, and at most 4 scenes run at the
same time. The scenes `duo-...` have two real agents. No new model call starts after
the cost limit (`--limit`, in USD). The report goes into `playground/scenes/out`: a
table and each transcript. `playground/scenes/cast.py` holds the scenes.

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
`agentd/src/agentd/instructions.md` tells the agent how to change its program.

This repository is public. Do not commit secrets, names, addresses or entity IDs
of a real home.

The [MIT licence](LICENSE) applies only to `components/default-template`.
