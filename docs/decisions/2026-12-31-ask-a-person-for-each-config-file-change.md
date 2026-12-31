# Ask a person for each change of a config file

## Context and Problem Statement

Home Assistant (HA) keeps a part of its configuration in YAML files. An agent that
helps with the home needs to read them, and sometimes to change them. HA has no API for
these files.

A config file can start programs on the machine of HA, and it can use each secret of
`secrets.yaml` by its name. A wrong file can stop HA at its next start. So a change
has more risk than a call of a service.

## Decision

An agent can read the files and propose a change. A person sees the difference and
approves each change.

- The right `tools.config_files` opens the reads and the proposals. It is off by
  default. `admin` does not include it.
- No right and no setting writes with no question. The rights on automations have such
  a right (`change`), but the config files do not.
- The hagent integration does the work inside HA. It has an option of its own, off by
  default. So a person in HA can close the files for the whole app.
- The app and the integration both check each path and each content. Each has its own
  code, and both run the same list of cases.
- The approval names the digests of the old and the new content. The write does exactly
  this, or nothing.
- HA checks the new configuration in a process of its own, on a copy of the folder. The
  live folder gets a file only after the check.
- Before the approval, the check imports only integrations whose code runs in HA already.
  The check of all integrations runs after the approval, before the write. The process is no
  sandbox: the code of an integration has the rights of HA there.
- A journal on the disk is the only truth about a write that did not end. The app says that
  nothing is written only when no file has the change.
- The integration refuses a change whose undo the limits or the rules would refuse. A repair
  of a broken configuration has no undo. The card says so with the reason, and the approval
  names it.
- The write reloads nothing. A person starts the reload or the restart.

The operator must read each change. A small correction needs an approval too. We accept
this, because the operator asked for it.

The check needs from some seconds to some minutes, and memory for a second process of
HA. It cannot see a problem that occurs only at run time.

Between two renames, a power cut can leave a part of the change on the disk. The
integration ends the write at the next start, but HA can read the files before that. No
file system can rename some files in one step, so we accept this.

## Alternatives Considered

- A right that writes with no question, as for automations. A model error could then stop
  HA, or start a program there, before a person sees it.
- Mount the config folder in the app. The app then needs access to the disk of HA, and it
  could also read the secrets. It does not work with HA on another machine.
- Check the change in the running HA with `check_config`. That check reads only the live
  folder. A bad file would be on the disk during the check.
- Load each integration also before the approval. The check then finds more problems for the
  agent. But a proposal could start the code of a custom component that nobody approved.
- Refuse each change with no undo. An agent could then not repair a broken configuration.
- Check in the event loop of HA. A large configuration would stop the home for some
  seconds.
- Write first, and put the old content back after a problem. A stop of HA between the
  two steps would leave the bad file.
