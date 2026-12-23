- Machine agents: a machine has one folder of hagent, `/hagent`, with three
  read-only mounts. `/hagent/ipc/hagent.sock` is the channel socket,
  `/hagent/bin` holds the tools of the app (a README until hagent-cli), and
  `/hagent/run` holds the env file and the files of the brief, the skills and
  the limits. `/opt/hagent`, `/run/hagent` and the `hagent` stub program are
  gone. `HAGENT_SOCKET` is now `/hagent/ipc/hagent.sock`.
- Machine agents: a machine of the old layout keeps its channel while it runs
  and moves to `/hagent` at its next start or after a revert. The app does not
  restart it. Image version 11. Run `deploy/machine/update-agent.sh` on each
  machine of an older image, then restart the machine: the old image loads
  only `/opt/hagent/env`.
- Machine agents: the app moves a machine only when its image is version 11
  or later. An older machine keeps the old layout and shows the problem
  `image_outdated`. The app refuses to create a machine from an image with no
  `hagent.image_version` of 11 or later. The availability check only logs a
  warning, so the machines that exist keep running.
- Machine agents: a program in `/hagent/bin` has mode 0755.
