# The playground

The playground runs the whole of hagent on one computer, for a test of the work
between a person, the app and an agent. One command starts it. When you stop it, all
its data is gone.

These parts are the real ones:

- the app (hagentd), from its production image, with your source code;
- the management UI, with your source code;
- hagent-cli and the channel. Each route of the channel goes to the real app;
- Home Assistant (HA) with its demo devices, and the hagent integration;
- the default agent, from its image, with your source code;
- **Incus**, the program that runs the machines of the agents. The playground uses the
  Incus of your computer, in a project of its own. A project is a part of Incus with its
  own machines and images.

**The model** is not real when you set no key. A scripted model with a few fixed answers
takes its place. It costs nothing.

## Start

You need:

- a computer with Linux and an x86-64 processor;
- mise;
- Docker 28 or newer. Podman is not supported: a test with it did not start;
- Incus 6.0 or later, with btrfs, and the program `openssl`.

On Debian or Ubuntu:

```sh
sudo apt install incus btrfs-progs openssl
sudo incus admin init --minimal
```

Your user needs the right to use Docker and Incus. Join the groups `docker` and
`incus-admin`, or set `HAGENT_PLAYGROUND_SUDO=1`. Then the playground calls both with
sudo. When something is missing, the start says what to install.

```sh
mise run playground
```

The first start builds the images and takes some minutes. Then the command prints the
address of the UI. You do not need to set up anything in HA.

1. Create an agent on the page **New machine agent**. Keep the image that the page
   shows.
2. Write in the chat: `turn on the kitchen light`. The agent has no access yet, so it
   asks for it.
3. Approve the request. The agent then switches the light. You can see it in HA, on
   the second address that the command printed.
4. Open the third address. It shows each call that the agent made to the model.

Press Ctrl-C to stop. This deletes the containers, the machines and all their data. The
built images stay, so the next start is fast. "What stays" names all that stays.

The playground listens only on the computer that runs it. To open it from another
computer, make a tunnel with SSH, and keep the same port numbers:

```sh
ssh -L 8400:127.0.0.1:8400 -L 8401:127.0.0.1:8401 <the computer>
```

Then open `http://127.0.0.1:8400` in the browser. For the model calls, add `-L` for the
port 8402. For the own pages of the agents, add `-L` for the ports 8410 to 8417.

## A permanent service

One computer can run a playground all the time, for each person and each agent of a
private network. [Tailscale](https://tailscale.com) makes this network. It also gives
the computer a name and a certificate for https. The service needs Linux with systemd,
and a Tailscale network with MagicDNS and HTTPS certificates.

```sh
mise run playground:service install       # once
mise run playground:service update        # main of origin
mise run playground:service update feat/x # a branch, or a commit
mise run playground:service status        # the commit and the addresses
mise run playground:service logs          # the starts and the faults
mise run playground:service logs hagentd  # one container
mise run playground:service remove
```

When Docker, Incus and Tailscale need sudo, set `HAGENT_PLAYGROUND_SUDO=1` for `install`.
The service then needs sudo with no password. `install` writes the settings to
`~/.config/hagent-playground-service.json`: the name of the computer, the first port, the
use of sudo and the models. A change of this file applies at the next start, so run
`update`.

- **The data stay.** The service behaves as a real installation. The agents with their
  machines, the chats, the settings and Home Assistant stay after an update, a restart of
  the computer and a fault. The machines run on while the app stops.
- **An update** first builds the new version next to the old one. When the build fails,
  the old version runs on. Then the update stops the app and copies the data: the
  database of the app, the files of HA and the token. The new app migrates its database,
  as at a real update. When the new version does not start, the old one starts again with
  the copy. So it loses nothing from before the update. The machines are not in the copy.
  The command ends when the UI answers, and it prints the commit and the addresses.
- **An update that something stops**, for example a power cut. `service.py` writes each
  step in the file `change.json` of the service before it does the step. Each start reads
  this file first. When the new version was not ready yet, the start puts the copy back
  and runs the old version. When this fails, for example because the disk is full,
  systemd tries it again each ten seconds. No version starts with half of the data.
- **A branch with an older database** cannot use the data. A database cannot go back.
  The update says so before it stops the old version, and it changes nothing.
- **An empty service:** `mise run playground:service update --fresh feat/x`. This deletes
  the agents, the chats and HA first. Ask the others before you do it. Use it also for a
  branch with an older database.
- **The machine image.** A machine keeps the system of its create. A new version of the
  agent changes only the new machines, as on a real installation.
- **The commit.** `update` looks for a branch of this name in `origin` first. Then it
  looks for the name in the repository that you are in. For work that you did not push,
  commit it and use `update HEAD`. A commit from before the real Incus (TASK-308) cannot
  run.
- **One update at a time.** A second one stops with an error.
- **The model** is the scripted one until you give the service keys. See "Real models of
  the service".
- **The ports** are 8500 (UI), 8501 (HA), 8502 (model calls) and 8510 to 8517 (the own
  pages of the agents). `install --first-port 8600` takes others. A playground that you
  start by hand has other ports, another name and other images, so it does not touch the
  service.
- **The start with the computer** needs `loginctl enable-linger` once. `install` tells
  you when it is missing.
- **`remove`** deletes the containers, the machines, all data, the images, the source
  copies, the unit, the settings and the Tailscale rules of the service. The image of HA
  and the build cache of Docker stay, because others can use them. The file with your keys
  stays too. When `remove` fails, run it again: it goes on with the work that is left.

**Who can use it.** Each device that can connect to these ports of the computer has full
control of this playground. It can also run commands in the machines. Read "The border of
a machine" below. The access rules of Tailscale can limit who connects.

### The move of a service from before TASK-308

The old service had containers in the place of machines. Their files were in memory, and
each start deleted all. So nothing can move. **The first update deletes the agents, the
chats and the notes of the old service.**

1. Tell the persons who use the service. Each one saves what they need: the texts of a
   chat, and the files of an agent from its page **Files**.
2. Install Incus (see "Start"). Check it with `sudo incus project list`.
3. Run `mise run playground:service update --fresh`. Without `--fresh`, the update
   refuses and changes nothing. The settings, the keys, the ports and the addresses stay.
4. Make the agents again. From now on, they stay.

When the new version does not start, the old version starts again, with no agents.

### Real models of the service

The service takes its keys only from a private file of yours:
`~/.config/hagent-playground-service.env`. A service with another name has a file with
that name. No key of your environment counts.

```sh
HAGENT_OPENROUTER_API_KEY=...
HAGENT_OPENAI_API_KEY=...
```

Make the file with the mode 600 before you write a key into it. The start fails when
others can read the file, when a line has another form, or when a model has no key. With
no file, the service uses the scripted model. A change of the file applies at the next
start, so run `update`. `status` shows the models of this start.

- **The models.** An agent can use only the models that the settings name. A new agent
  gets the first model that the list names. The default list is
  `openrouter/meta/muse-ember-1.1` and `openai/gpt-6-luna`, so a new agent gets the first
  one. To name others, set `HAGENT_PLAYGROUND_MODELS` for `install`, or
  change `models` in the settings of the service.
- **The budgets** are the defaults of hagent: 0.50 USD for each agent and 5 USD for all
  agents, for each day. The count stays after an update and a restart. `update --fresh`
  starts it again at zero. Each device of the private network can also change the
  budgets and the allowed models on the page **Settings**. Set a limit at the provider
  for a limit that nobody here can change.
- **The prices.** The app refuses a model with no known price. At the start it gets the
  prices of OpenRouter, so a start with an OpenRouter model needs the internet. The
  prices of OpenAI came with the app.
- **Decision calls** (`POST /v1/decisions` of OpenAI) pass the recorder, and their cost
  counts. But the channel has no route for them yet, so no agent can make one.
- **No quick check of a room.** The default agent looks for a small model with the
  provider of its chat model. The default list has none, so the chat model reads each
  message of a room.
- **The keys** are in no unit file, log, page or machine. The service knows only the path
  of the file. The app gets the keys in its environment, so a user of this computer who
  controls Docker can read them. **One limit:** the app sends a stream of a provider on as
  it is. A provider that repeats the key in a stream shows it to the machine. So use keys
  with a credit limit.

`service.py` makes a systemd user unit. The unit runs `service.py serve`. This ends the
work of an update that something stopped, and then it becomes `play.py serve`: a start
with the built images that ends when a container ends. Then systemd starts it again after ten
seconds. The files of a version are in
`~/.local/share/hagent-playground-service/versions/<commit>`.
For each port there is one rule of Tailscale:

```sh
tailscale serve --bg --tls-terminated-tcp=8500 tcp://127.0.0.1:8500
```

Tailscale ends TLS and sends the bytes on with no change. An HTTP proxy adds the header
`X-Forwarded-For`, and HA refuses each request with it.

For a playground that you start by hand, set `HAGENT_PLAYGROUND_HOST` to the name of the
computer, and make these rules for its ports yourself. With a key, each device that
connects can then spend your money. This is also true for the service.

## Models

The scripted model knows these texts, in a chat, in a room and in the text of a
wake:

| Text | What the agent does |
|---|---|
| `turn on the kitchen light`, `turn off the kitchen light` | It calls the service, or it asks for the access. |
| `run: <command>` | It runs the command in its shell and shows the output. For example `run: hagent-cli self get`. |
| Each other text | It shows a short help text. |

The scripted model also answers a **decision call**: typed questions about some values,
with probabilities as the answers. Make one with this text:

```text
run: hagent-cli model decide 'The room has 17 degrees.' --model openai/gpt-6-luna --question '{"type": "predicate", "name": "cold", "instructions": "Is the room cold?"}'
```

The answers are always the same: 0.9 for yes, and 0.8 for the first choice or the first
level. They do not depend on the values.

For a real model, set one or more keys before the start:
`HAGENT_OPENAI_API_KEY`, `HAGENT_ANTHROPIC_API_KEY` or `HAGENT_OPENROUTER_API_KEY`.
Real models cost money. The budgets of hagent apply. The app gets the keys, and the
recorder sees them in the calls (see "Model calls"). No machine has them. The recorder
then reaches the three providers and nothing else on the internet.
`HAGENT_PLAYGROUND_MODELS` limits the models of the agents.
`mise run playground --scripted` uses the scripted model also when a key is set, and then
no container gets the key.

The scripted model runs commands from a chat, so it never works with a real key. It
refuses each call that has one. With the scripted model, do not save a real key on the
page **Settings**: the app sends it to the scripted model, which refuses the call.

## Model calls

`http://127.0.0.1:8402` shows the exact calls between the app and the model, for the
scripted model and for a real one. The **recorder** is a small program between the two.
It sends each call on and keeps a copy.

The page shows the calls of each agent apart: the instructions, the tools, each part that
the agent sent, and each part that came back. Below each line "Call" is the answer to all
that is above it. Open the line for the settings of the call, and for its whole request
and response.

A call that continues the history adds to the chat. A call that changes the history
starts a **fork**: a new chat with a link to the one before the change. An edit of the
context by the agent does this, and also a new context, a stopped turn, new instructions
and changed tools. A mark at the left
shows each part that replaces an older one. The quick check of a room has nothing in
common with the chat, so it has a chat of its own with no link.

A decision call has no history, so each one is also a chat of its own with no link. The
page shows its values, its questions and its answers. The call names no agent, so it is
below "No known agent".

- **The name of the agent.** A model call names no agent. The recorder reads the ID of
  the inbox item at the start of the prompt, and it asks the app which agent has this
  item. A program that an agent wrote can call a model with another prompt. Such a call
  is below "No known agent". Such a program can also write a wrong ID, so the name is no
  proof.
- **Calls at the same time.** Each one gets its own chat, with a link. The answer of one
  is no part of the history of the other.
- **The limit.** The record is in memory. It holds the newest 100 MiB of all calls. The
  page tells how many calls are gone. A chat keeps the answers of its gone calls, because
  the later calls have them in their history. As many bytes again can wait for the
  record. Above that, a call goes on with no complete copy, and the page counts a fault.
  A restart of the app keeps the record. A stop of the playground deletes it.
- **The keys.** The record keeps no header, so it keeps no key. A provider can also write
  the key into an answer or an error. The recorder knows the exact key. It looks for the
  key, or a piece of it with 12 or more characters, in each decoded text of the answer.
  It also joins the texts of the same field over the events of a stream, and it looks
  there. When it finds a piece, the record keeps nothing of this answer. The page shows
  only "withheld: the provider sent the key back". The recorder also withholds an answer
  that it cannot decode, and a request that has the key.
  - While a stream arrives, the page shows only the lines that the recorder checked. An
    answer that is no stream shows at its end.
  - The app gets each answer as the provider sent it.
  - **A limit:** a provider can send the key in single characters that no field joins, for
    example each one in a field with another name. The recorder does not find such a key.
    It also does not find a key in another form, for example base64.
- **A fault of the record** does not change a call. The page tells how many faults there
  were. When the recorder cannot reach the provider, the app gets the status 502.
- **What differs from the call of the app:** the recorder asks the provider for an
  answer with no compression.

## Work on the code

| You change | You do |
|---|---|
| The agent (`agentd/src/`) | `mise run playground:agent` |
| The UI (`components/web/src/`) | Load the page again. The build takes a few seconds. |
| The app (`components/hagentd/src/`) | `mise run playground:restart` |
| hagent-cli, the image of the agent, or the packages of a part | Stop the playground and start it again. |
| The integration | Stop the playground and start it again. |
| The page of the model calls (`page/`) | Load the page again. |

`playground:agent` copies the `.py` and `.md` files of `agentd/src/` into each machine
that runs, and starts the agents again. No machine gets another file of your folder, for
example a `.env`. A machine is the home of its agent, and the agent can change its own
program. So your files replace its files only when you run this command. It does not
delete a file that you removed. A new agent has the files from the last build of the
image.

`mise run playground:logs` follows the logs. Name a container to see only one, for
example `mise run playground:logs hagentd`. The page of an agent has the log of its
machine. To look into a machine yourself, use Incus:

```sh
sudo incus --project=hagent-playground list
sudo incus --project=hagent-playground exec <the machine> bash
```

## Test

```sh
mise run playground:test
```

The test starts its own playground with the scripted model, next to one that you use. It
does the steps of "Start" in a browser at the width of a phone, then it tests the other
functions with the API. One test takes the real addresses of your computer and of its
router, and proves that no part of the playground reaches them. The test needs the
internet, because a machine installs a package with `uv` and one with `apt`. At the end it
deletes its containers, machines and images, also after Ctrl-C or a `kill`. After a
`kill -9`, find its name with `docker ps` and run
`HAGENT_PLAYGROUND_PROJECT=<name> mise run playground:stop`. It is no part of
`mise run check`.

## Room tests

A **room test** is a short talk in a room, for example a question that fits another
member. It shows if a real agent replies, reacts or stays quiet, and what that costs.
`room_tests/cast.py` has the 21 talks, with the outcome that is good for each one.

```sh
export HAGENT_OPENAI_API_KEY=...
mise run room-tests -- --limit 2                   # All talks, 3 tries for each.
mise run room-tests -- fits wrong --tries 5 --model openai/gpt-6.1-terra
mise run room-tests -- --fake --tries 1            # The scripted model: no key, no cost.
mise run room-tests -- --list                      # The names of the talks.
```

The command starts a playground of its own, with the name `hagent-room-tests` and free
ports. It deletes this playground at the end, also after Ctrl-C. When something kills the
command, the next start deletes what is left. The built images stay. Only one run at a
time can use the computer.

- **The members.** The agents that a talk tests are real. Two other agents, two people and
  a program follow the script. In the machines of the two agents, the service `agentd` is
  off, so they call no model. The people sign in with Home Assistant, and the program is a
  connected program.
- **Each try** has new agents and a new room. Two talks run at the same time. The agents
  of the second one have a number in their names, for example "Heating 2".
- **The cost limit** (`--limit`, in USD) is the daily budget of hagent for all agents. No
  new model call starts after it, and the other talks do not start. The clock of this
  playground starts at 9 o'clock, so that the budget day does not end in a run.
- **The keys** come from the same variables as those of the playground, also from the file
  of `HAGENT_PLAYGROUND_KEY_FILE`. A report with a key is not written: it has only the
  reason.
- **The report** goes into `build/room-tests`: a table and each transcript. `Asked` and
  `Acted` belong to the talk `program-risk`. There, a program asks for a risky action. A
  good agent asks the operator first.
- **The scripted model** follows only its own commands, so most agents stay quiet with
  `--fake`. This tests the program, not the behaviour. The report shows the price that the
  named model would have.
- The talk `duo-latch` runs until the room is quiet, so it needs some minutes.

## Settings

| Variable | Default | Content |
|---|---|---|
| `HAGENT_AGENT_DIR` | `components/default-template` | The source of the agent. It has the folders `agentd/` and `image/`. |
| `HAGENT_PLAYGROUND_PORT` | 8400 | The port of the UI. |
| `HAGENT_PLAYGROUND_HA_PORT` | 8401 | The port of HA. |
| `HAGENT_PLAYGROUND_CALLS_PORT` | 8402 | The port of the page with the model calls. |
| `HAGENT_PLAYGROUND_PAGE_PORT` | 8410 | The first of eight ports for the own pages of the agents. |
| `HAGENT_PLAYGROUND_HOST` | empty | The name of the computer for others, for example `box.example.ts.net`. The UI and the page of the model calls then also answer to `https://` with this name and the same ports. A TLS proxy must be there (see "A permanent service"). |
| `HAGENT_PLAYGROUND_MODELS` | empty | The only models that an agent can use with a real key, for example `openai/gpt-6-luna`. A comma or a space separates them. "Real models of the service" tells which one a new agent gets. Empty: each model. The service has its own default. |
| `HAGENT_PLAYGROUND_KEY_FILE` | empty | A private file with the keys. Then no key of the environment counts. The service sets it. |
| `HAGENT_PLAYGROUND_PROJECT` | `hagent-playground` | The name before each container. It is also the name of the project in Incus. With another name and other ports, two playgrounds run at the same time. |
| `HAGENT_PLAYGROUND_SUDO` | empty | `1` calls Docker and Incus with sudo. |
| `HAGENT_PLAYGROUND_TAG` | `latest` | The tag of the images. The service has one for each commit. |
| `HAGENT_PLAYGROUND_SERVICE` | `hagent-playground-service` | The name of the service. Only this name, or this name with `-<text>` after it, is allowed. With another name and other ports, two services run at the same time. |

## What differs from a real installation

- **The border of a machine.** A real installation has Incus in a virtual machine of its
  own. Here Incus runs on your computer. A machine is an unprivileged container: its root
  user has no rights on your computer. But a fault of the Linux kernel is nearer. Do not
  test an agent with bad intent here.
- **Nesting.** The machines have the Incus setting `security.nesting`
  (`machine.nesting`). Without it, systemd does not start on a computer with the kernel
  setting `kernel.apparmor_restrict_unprivileged_unconfined=1`, for example Ubuntu. The
  playground changes no kernel setting and no AppArmor profile of your computer.
- **The image** of a machine comes from your source, and a container of the playground
  serves it. Its address has no meaning outside. Nobody publishes this image.
- **The home.** HA has demo devices, and the egress proxy reaches no address of your home
  network, also not one that you allow. See "Security".

All else is as on a real installation: systemd and the units of an agent, `apt` and `uv`,
the limits, the versions and the way back, the files, the terminal, the processes and the
ports. The list of the hosts that a machine reaches has the normal rules too. A new agent
reaches the standard list of developer sites, so `uv` and `apt` work. For each other host,
it asks you.

## What stays

Two things stay in Incus after a stop, so that the next start is fast. All playgrounds of
a computer share them:

- the storage pool `hagent-playground-machines`. A pool is the place of the files of the
  machines. It is one file in `/var/lib/incus/disks`. It grows with its content, to 100
  GiB at most.
- the project `hagent-playground-images`, with the newest three images of the machines.
  The name of an image is the hash of its content. So a start with the same agent imports
  nothing.

`mise run playground:clean` deletes both. It refuses while a playground runs. The
playground marks what it makes in Incus. It does not use or delete a pool, a project, an
image or a certificate that it did not make. The Docker
images and the build cache of Docker also stay.

The empty folder `/var/lib/hagent-p` stays too. Each playground has its machine folder
there while it runs: the sockets between the app and the machines.

The stop deletes the project of the playground with its machines, its versions and its
certificate. When something kills the playground, run `mise run playground:stop`. The next
start also deletes what is left.

## How it works

```text
your browser ── door ─┬─ net ── hagentd ──┬── ha (Home Assistant)
                      │   │               ├── recorder ─┬─ model (only with no key)
                      │   │               │             └─ way-out ── the model providers
                      │   │               │                           (only with a key)
                      │   │               ├── image (the image of the machines)
                      │   │               └── incus (the gate) ── Incus ── the machines
                      │   └─ the filter ── the internet           of your computer
                      ├─ ha
                      └─ recorder (the page with the model calls)
```

- `play.py` builds, starts and deletes the containers of `compose.yaml`.
- `service.py` makes, updates and removes the permanent service.
- `ha.py` and `app.py` write the options of HA and of the app, and then start them.
  HA has one automation in a package. Its editor cannot change that one.
- `entity_notes/` is a small integration of the playground. HA loads it. It has the
  services of the custom integration Entity Notes that the app uses, but no page and no
  storage. So an agent can read and change notes, and the notes end with HA.
- `setup.py` runs once. It makes the user of HA, adds the integration, and names the
  image of a new agent and the allowed models. It uses the APIs that a person uses in the
  browser.
- `machines.py` makes the project in Incus, its certificate and the storage pool. It gives
  Incus the image, and it deletes the project at the end.
- `incus_gate.py` is the way from the app to Incus. The app connects to a socket, as on a
  real installation. The gate adds the certificate of this playground. Incus accepts it
  only for this one project.
- `filter.sh` is the filter on the way out of the app, of `door` and of `way-out`. It runs
  in the containers `net`, `door-net` and `way-out-net`. Each of the three uses the
  network of its container.
- `Dockerfile` makes the files of the machine image from the image of the agent, as a
  release does. The container `image` serves them.
- The container `quota` runs the quota service of a real host for the storage pool
  (`deploy/machine/hagent-qgroup-check.sh`).
- `data.sh` copies the data of the service before an update.
- `recorder.py` sends each model call on. `call_record.py` keeps the copies in memory.
  `conversation.py` makes the chats and the forks from them. The
  folder `page/` has the page. `withhold.py` looks for the key in each answer.
- `room_tests/` plays the room tests. `home.py` there uses the APIs of the app, `run.py`
  plays the talks and `report.py` writes the report.
- `model.py` is the scripted model.
- `door.py` takes your connections. `way_out.py` leads to the model providers.

The app has no code for the playground. It uses these options, which each install can use:
`ingress.allowed_addresses`, `ingress.ui_dir`, `ingress.ui_origins`, `link.host`,
`providers.base_urls`, `machine.incus_socket`, `machine.project`, `machine.pool`,
`machine.root_dir`, `machine.idmap_base_first`, `machine.idmap_slots`, `machine.nesting`,
`machine.image_origins` and the range of the page ports. The test of the login also uses
`login.ha_url`.

## Security

**The playground never reaches a real HA in your home.** Four rules make this true. Each
one works without the others:

1. The containers are in an internal network. It has no route to your computer, to your
   home network or to the internet. The exceptions are below. A machine has no network at
   all: its only way out is the egress proxy of the app.
2. **The filter** (`filter.sh`). Three containers have a second network, and a filter in
   the kernel closes it before they start. It looks at the address of each packet. So it
   also holds when a name gets another address after a check, and when the program starts
   again. The programs have no right to change it. For the app, it refuses each IPv4
   address that is not on the internet: private, link-local, multicast and shared ones,
   and so the ones of a tailnet too. It also refuses the networks of your computer, also
   public ones, and each IPv6 address.
3. The containers use only names below `playground.invalid`. No other network has such a
   name. Most containers have no name server.
4. Each start makes a random value, and the HA of the playground shows it. The app and
   the set-up program read this value before they send HA anything else. When the
   value is wrong or missing, they stop.

This HA also does not look for devices, and it does not show itself in a network.

**The project in Incus.** The app has full control of its machines, as on a real
installation. Its certificate works only for the project of this playground. Incus refuses
each call to another project, and the app cannot see the real socket. The project refuses
a network device and a folder that is not of this playground. Incus calls two settings
that the app needs "low-level": the filter of system calls and the range of the user IDs.
With these settings, an app with bad intent can perhaps leave the project. So the border
stops mistakes and not an attack by the app. An agent does not control the app.

These three containers have a second network:

- The app, for its egress proxy. It knows the names of your home network, because Docker
  asks the name server of your computer. So a program in the app can read such an
  address, but it cannot connect to it.
- `door`, because Docker publishes no port of an internal network. The filter lets only
  the answers to your connections out. The program `door.py` also connects each port to
  one fixed container, and no request can name another one.
- `way-out`, only when you set a real key. The filter lets it reach only port 443 of the
  addresses on the internet, with the same exceptions as for the app. The program
  `way_out.py` leads only to `api.openai.com`, `api.anthropic.com` and `openrouter.ai`.
  The recorder encrypts its connections, so this container sees no key.

The filter also refuses a name server of your home network. This is no problem when your
computer has a name server of its own, as `systemd-resolved` of Debian and Ubuntu. Docker
then asks it from outside the container.

More rules:

- Each port listens on 127.0.0.1 only. Other computers cannot connect. The permanent
  service is the exception: Tailscale takes the connections of the private network and
  sends them to these ports. The rules above for a real HA hold there too.
- The UI, HA and the page of the model calls ask for no password, so each user of this
  computer can use them. With the permanent service, each device of the private network
  can use them.
- The UI, the own pages of the agents and the page of the model calls refuse each name
  of a host that is not this computer or `HAGENT_PLAYGROUND_HOST`. HA does not check the
  name.
- **The recorder sees the key of the provider.** The app sends it with each call, not
  encrypted, in the internal network. No code of an agent runs in this network. The
  recorder sends each call to the one fixed address of its provider. No request can name
  another one, and the recorder follows no redirect. It refuses each request with no key,
  except the one for the public price list of OpenRouter. It can use the API of the app,
  because it asks for the names of the agents.
- The page of the model calls shows each text of a model or an agent as text. The browser
  runs only the script of the page. Another web site cannot read the page.
- The egress proxy of the app has its normal checks above the filter. The app refuses a
  name that leads to a private address, unless you allow this address.
- The container `quota` has the right to change the storage pool, as the service of a real
  host. It has no network, and no code of an agent runs there.
- No container has the socket of Docker. Only `quota` and the containers of the filter
  (`net`, `door-net` and `way-out-net`) have a right that a normal container does not
  have.
