# Start machine agents from published images

## Context and Problem Statement

ADR 2026-12-23 "Keep agent programs out of this repository" moved the default
agent to its own repository. A new machine started from a plain image and a git
repository, the **template**. A script of the template installed the agent at
the first start of the machine.

This has four problems:

- The first start installs packages from the web. A fault of one package server
  gives a machine with no agent, and the person sees it only after the create.
- Two machines of the same commit can hold different packages.
- This repository still builds the plain image, and the operator imports it by
  hand.
- The app runs git on a repository that it does not trust. It needs limits for
  memory, output, host keys and deploy keys.

### Terms

| Term | Meaning |
|---|---|
| Machine image | One file with the root file system of a machine. It holds the system and the agent program. |
| Release | A published version of an image, with a file that holds its SHA-256. |
| Image contract | The rules that an image must follow (design-machine section 3.5). |

## Decision

A new machine agent starts from a published machine image. The app downloads the
image of a release over `https`, checks it and imports it into Incus.

- **Address.** The setting `machine.default_image` names the image. The built-in
  value is the newest release of `hagent-default-template`. A person can give
  another address for one agent. Only a person changes the setting, because the
  code of the image runs as root in the machine.
- **Pinned hash.** The page shows the release and the hash before the create. The
  agent record keeps both. The app takes no other file for this agent.
- **Untrusted file.** The app limits the size and the time of the download. A
  separate process with a memory limit checks the content and unpacks nothing.
- **Metadata.** Only the app writes the Incus metadata of an image. Incus runs
  the templates of the metadata on the host, so the app takes none from a
  download.
- **Contract version.** The app takes one version of the contract. Another
  version makes no agent.
- **Ownership.** A machine owns its copy of the image, as in ADR 2026-12-23. The
  app never updates it. The app removes only unused images that it imported.

**Accepted costs.**

- The hash comes from the server of the file. It protects against damage, not
  against a publisher with bad intent. A signature needs a key that the person
  trusts, and no publisher has one now.
- The create waits for the download and the import. The first create of a
  release can last some minutes.
- The data folder needs room for the file, and the Incus pool for the image.
- A person who wants a changed machine must publish an image, not a git
  repository.
- A new contract version needs a new image before the app can make an agent.

## Alternatives Considered

- **Keep the git template.** A person can change a repository with less work than
  an image. But the first start then depends on package servers, and the app
  keeps the code that runs git on untrusted data.
- **Take a complete Incus image with its metadata.** Incus can import such a file
  from an address with no code of the app. But the metadata can hold templates
  and properties of the publisher.
- **Use an OCI registry.** Registries have digests and tools. But Incus 6.0, the
  version of Debian 13, cannot use an OCI image, and these images do not start
  systemd as a rule.
- **Import by hand.** The app then needs no download. But each install needs a
  step on the host for each release, and the agent record cannot name the
  release.

## More Information

- Replaces these parts of [ADR 2026-12-23](2026-12-23-keep-agent-programs-out-of-this-repository.md):
  "Default agent", "New machines" and the template in "Ownership" and "Web
  access". Its other parts stay.
- Backlog: TASK-264 and its subtasks.
- Revisit when a publisher signs its images, or when Incus on Debian can use OCI
  images.
- On 29 December, TASK-281.4 changed the built-in address to the image of the
  `default-template-v1.2.0` tag in this repository. The app release now selects
  the built-in image tag.
  [Keep the default agent with the app](2026-12-29-keep-the-default-agent-with-the-app.md)
