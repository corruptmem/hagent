- A machine has one folder for hagent, `/hagent`, with three
  read-only mounts. `/hagent/ipc/hagent.sock` is the channel socket,
  `/hagent/bin` holds the tools of the app, and
  `/hagent/run` holds the env file and the files of the brief, the skills and
  the limits. `/opt/hagent`, `/run/hagent` and the `hagent` stub program are
  gone. `HAGENT_SOCKET` is now `/hagent/ipc/hagent.sock`.
- A program in `/hagent/bin` has mode 0755.
