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

This repository is public. Do not commit secrets, names, addresses or entity IDs
of a real home.

The [MIT licence](LICENSE) applies only to `components/default-template`.
