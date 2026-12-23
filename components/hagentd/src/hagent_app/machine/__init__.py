"""The machine harness (ADR 2026-12-08 "Add a sandbox harness with a minimal
outer shell", ``docs/design-machine.md``).

The app is the outer shell of each machine: an unprivileged Incus system
container that runs its own agent. The package holds the Incus client and
its allowlist, the machine lifecycle, the channel server and the harness.
"""
