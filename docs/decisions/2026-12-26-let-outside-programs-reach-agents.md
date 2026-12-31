# Let outside programs reach agents

## Context and Problem Statement

A person works with other programs that must reach an agent of hagent. Examples are a
coding agent on a laptop and a script that runs each night. They want to send a message
to an agent, or to change its files. Today only two ways exist:

- The UI, which is for a person with a session.
- The action `hagent.invoke`, which is for automations in HA.

A session has all rights of the operator. A program must not have them: it can read
text of an attacker, and its secret lies on another computer.

### Terms

| Term | Meaning |
|---|---|
| Connected program | A program outside hagent that a person gave access. |
| Access | The record of this decision: the person, the agents and the permissions. |
| Authorisation server | The part of OAuth that asks the person and gives out the secrets. |
| MCP | Model Context Protocol, a standard with which a program finds and calls tools. |
| Branch of a program | A git branch that a program pushes, and that the agent can merge. |

## Decision

- **One access model for each way in.** An access names its agents and has the permissions
  `message`, `read` and `propose`. It is never the operator. There is no access to "all
  agents", so a new agent is not open to old programs.
- **OAuth is the normal way, and hagent is the authorisation server.** The person has a
  session already, so one page with one button is enough. HA only tells hagent who the person
  is. The access tokens of HA have no limits on what they open, so hagent never takes or
  gives one.
- **A program names itself with a client ID metadata document.** This is a public file at an
  HTTPS address. The host of the address is the proof of who published the program. The
  consent page shows it.
- **Access tokens are for programs that run with no person.** They have the same permissions,
  and the person selects the end.
- **MCP is the interface.** Coding agents know it already. The command-line program uses
  it too, so there is no second API.
- **A message of a program is a normal invocation with its own source.** The agent sees the
  program and the person. The budget of the agent applies.
- **A program reads what the agent committed, not the machine.** The machine can hold files that
  nobody committed, for example keys. The MCP tools read the last commit of `main` and hide the
  secrets that the app knows. `git clone` gives the full history and hides nothing. The consent
  page says so.
- **A program changes files only through a branch of its own.** It pushes the branch to
  hagent. The agent fetches it from its git origin, reviews it, tests it and merges it.
  TASK-299.2 removed the first form, a **proposal** with a state and its own commands: git
  has branches, merges and deletes already.

Trade-offs:

- A program does not see changes that the agent did not commit.
- A change needs a turn of the agent, which costs time and money. But two writers never change
  the same folder, and the agent knows each change of its own code.
- hagent now holds an authorisation server. It is small: public clients, PKCE, and opaque
  secrets that are stored as hashes.
- hagent must reach the internet to read the document of a new program.
- An access stays after a sign-out of the person. It ends when a person ends it, when it is
  not used, or when HA removes the user.

## Alternatives Considered

- **Give a program the HA token of the person.** Rejected: the token opens all of HA, and
  hagent cannot limit it.
- **Only access tokens.** Rejected as the only way: the person must copy a secret, and such a
  secret often has no end.
- **Dynamic client registration.** Rejected: each caller can register a client with any name,
  and the MCP standard replaces it with metadata documents.
- **Write files in the machine directly**, with SSH or a file API. Rejected: a running service
  can load a half-written change, the agent does not know about the change, and its next
  commit takes it without a review.
- **Use the session of the UI.** Rejected: it has all rights of the operator.

## More Information

- `docs/design.md` section 6.1 and `docs/api.md` ("Connected programs") give the rules.
- ADR [Identify people with the HA login](2026-12-25-identify-people-with-the-ha-login.md).
