- The instructions of a machine agent now say that systemd can run a timer up to
  one minute late, and how to get an exact time.
- A machine with a full disk now always starts, and its agent can remove files.
  A restart gives the agent no more disk. The host needs the new quota service:
  `deploy/machine/README.md` section 6 gives the steps. Remove the old timer
  `hagent-qgroup-check.timer`.
- The chat and the machine screen name a full disk and the next step.
