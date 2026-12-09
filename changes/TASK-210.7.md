- Machine agents get versions of their machine (Incus snapshots,
  TASK-210.7). The agent saves a version through `POST /versions`. The
  app saves one each day while the machine runs, one before each
  definition change and one before each revert. Retention and a disk cap
  of 10 GiB (the exclusive size of the versions) remove old versions.
  The agent can save at most 60 versions in one day.
- The operator reverts a machine from the Code tab of the agent. The app
  first saves the state before the revert as the broken version. As an
  option, the machine shows it read-only at `/mnt/broken`. The agent then
  gets an AG-UI run with the event `reverted`. The operator removes
  `/mnt/broken` and deletes versions from the same screen.
- The operator exports a version as a gzip tar. The export leaves out the
  paths that the agent declares through `PUT /backup` (at most 100
  absolute glob patterns). The app container needs a read-only mount of
  the snapshot directory of the pool (`deploy/machine/README.md`).
- The version disk cap never removes the newest scheduled or agent
  version. When other versions fill the cap, a save fails with
  `too_large` and removes nothing. Retention keeps the version at
  `/mnt/broken`.
