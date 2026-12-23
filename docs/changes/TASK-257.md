- Machines: each machine has the program `/hagent/bin/hagent-cli`. It gives an
  agent each function of the channel as a command, for example
  `hagent-cli message post` or `hagent-cli ha list-states`. Start with
  `hagent-cli help`. The output is short text, or the exact answer with
  `--json`. An error gives its code, its reason and the next step.
  `docs/hagent-cli.md` is the reference. A new machine image also has the link
  `/usr/local/bin/hagent-cli`. An older machine uses the full path.
