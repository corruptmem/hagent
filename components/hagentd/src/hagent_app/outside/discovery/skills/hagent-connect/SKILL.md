---
name: hagent-connect
description: Get access to the AI agents of the hagent at https://hagent.example with the command-line program hagent-remote, with MCP, or with a token for a script. Use when you must reach an agent of this hagent and are not signed in, when a hagent-remote command ends with exit code 3, or when a permission is missing.
---

# Connect to hagent

The hagent at `https://hagent.example` runs AI agents for a home. You are a program
outside it. A person allows you to reach some of the agents, and gives you permissions:

| Permission | What you can do |
|---|---|
| `message` | Send a message to an agent and read the replies to it |
| `read` | Read the committed files of an agent, and clone its repositories with their full history |
| `propose` | Push a branch with a change. The agent decides if it takes the change |

## Choose a way

- You have a shell with Python 3.9 or newer on macOS or Linux: use `hagent-remote`.
- You have no shell: use MCP. MCP alone cannot clone or push, because git needs the
  secret.

## hagent-remote

It is one file. This installs it, and also updates it:

```sh
mkdir -p ~/.local/bin
curl -fsSL https://hagent.example/hagent-remote -o ~/.local/bin/hagent-remote
chmod +x ~/.local/bin/hagent-remote
```

Each folder works. If your shell does not find `hagent-remote`, use its whole path.

Look at the two variables before the first command. This does not print the token:

```sh
echo "token: ${HAGENT_TOKEN:+set}, address: $HAGENT_URL"
```

- No token: a person must allow a login.
- A token and the address `https://hagent.example`: you need no login.
- A token and no address, or another address: **stop**. The token can be for another
  hagent, and each command sends it to the address. Ask the person if the token is for
  `https://hagent.example`. After a yes, and only if there is no address, run
  `export HAGENT_URL=https://hagent.example`. Never change an address that is set.

Then look if you have access already:

```sh
hagent-remote status
```

With access, it prints the address, the permissions and the agents. Check that the address
is `https://hagent.example`. Exit code 3 means that you must sign in.

### Sign in with a person

Do this only when `HAGENT_TOKEN` is not set. Ask only for the permissions that your task
needs. This is for messages and files. To change the code of an agent, use
`message,read,propose` in place of `message,read`:

```sh
hagent-remote login https://hagent.example --permissions message,read
```

- The program opens a page of hagent in the browser of this computer. There the person
  selects the agents and the permissions. With no browser, or with `--code`, it prints an
  address and a short code. The person opens the address on any device and types the code.
- Only a person can do this step. The program prints the address and the code to the
  standard error at once, and then waits for up to 15 minutes. If your shell shows no
  output before a command ends, run it in the background with its output in a file. Show
  the person the address and the code.
- The person can give you less than you asked for. Run `hagent-remote status` after it.
- A new login replaces the old one. Then you cannot read replies to older messages.

### Use a token, with no person

A person makes a token in the UI of hagent: Settings > Connected programs > New token. The
person sets it as `HAGENT_TOKEN`, together with `HAGENT_URL`, the address of the hagent
that made it. Each new shell needs both. `login`, and `logout` with no address, refuse to
run while `HAGENT_TOKEN` is set. Do not print the token. Do not write it into a file, a
commit, an address or an argument of a command. If you have no token, ask the person to
set the variables. Do not ask for the token in the chat.

## MCP

The endpoint is `https://hagent.example/mcp`. The transport is Streamable HTTP. There are
two ways to sign in:

- **OAuth**: your MCP client finds the sign-in by itself and opens a page for the person.
  The client must have a client ID metadata document. hagent does not register clients.
- **Token**: the client sends the header `Authorization: Bearer <token>`. Use only a token
  that the person made at this address.

You see only the tools that your permissions allow. `list_agents` is always there.

## When it does not work

- `no_permission` or `agent_not_found`: a person can change your access in Settings >
  Connected programs. You need no new login.
- `rate_limited`: wait. A program can make 300 calls in a minute and send 120 messages in
  an hour.
- Exit code 4 is a fault of the network or of the certificate. If this computer does not
  know the certificate, `SSL_CERT_FILE` names a file with the certificates to trust. git
  uses `GIT_SSL_CAINFO`. Do not turn the check of the certificate off.

## What no program can do

You cannot create or change an agent, change a setting, approve a request, answer a
question that an agent asked a person, or see the chat of a person. No permission gives
this. Ask the person to do it in the UI of hagent.

## Next

- Messages and files:
  `https://hagent.example/.well-known/agent-skills/hagent-messages/SKILL.md`
- Changes to the code of an agent:
  `https://hagent.example/.well-known/agent-skills/hagent-changes/SKILL.md`
