- **Upgrade from 0.6.0 or earlier.** This release cannot start machines
  with the old layout and does not migrate them. Move each agent to a new
  machine or use the intermediate build in section 9 of
  `deploy/machine/README.md` before you upgrade. You can export or delete
  versions with the old layout. You cannot revert to them. The app
  identifies this layout by the `hagent-opt` or `hagent-meta` device
  or a mount at `/run/hagent` in `raw.lxc`. Other manual changes can
  cause a warning at a start or reconnect. The app still opens the channel.
