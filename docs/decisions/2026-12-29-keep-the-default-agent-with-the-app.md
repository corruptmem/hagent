# Keep the default agent with the app

## Context and Problem Statement

[The decision of 23 December](2026-12-23-keep-agent-programs-out-of-this-repository.md)
moved the default agent out of this repository. The app and agent had one
release. Updates could overwrite local changes. App tests also depended on
the agent source.

Since [the decision of 25 December](2026-12-25-start-machine-agents-from-published-images.md),
a new machine starts from a published image. An image contains the operating
system, the agent and its packages. A release of the app leaves each machine
alone. Separate repositories now make a change to the channel and its client
harder to review and test together.

## Decision

Keep the default agent and its image build in
`components/default-template`. Its tests in a room (the room tests) are in
`components/playground` since TASK-304. This replaces only the rule of 23 December
that kept the default agent outside this repository.

- Publish images separately with tags that start with `default-template-v`.
  A machine owns its copy. Only the agent or its operator updates that copy.
- Keep the channel API as the only contract with an agent. App tests use a
  stand-in. A test checks that neither component imports the other.
- Keep the Python projects and their dependency locks separate. Run both
  sets of checks from the root.

Keep the built-in image address on `hagent-default-template` until the
operator publishes an image here. At the switch, replace the rule of
25 December that selects the newest release. The address `releases/latest`
can point to an app release without an image. Use a specific image tag in
the built-in address. New installations then get a newer default image only
when an app release updates that tag. An operator can still set another
image address.

The repository now holds more history. Checks need a second Python version.
Image builds use CI time, and a change to the channel still needs to work
with agents from older images. The operator must select an image release
independently of the app release.

## Alternatives Considered

- Keep two repositories. This makes accidental imports harder, but a change
  across the channel needs two branches and two sets of checks.
- Ship the agent with each app release. This gives one version to track,
  but couples releases again and risks local changes on an update.

## Implementation

On 29 December, TASK-281.4 switched the built-in address to the image of the
`default-template-v1.2.0` tag in this repository. To select the next default,
change that tag in `DEFAULT_IMAGE_URL` for an app release.
[Image address](https://github.com/corruptmem/hagent/releases/download/default-template-v1.2.0/machine.tar.xz)
