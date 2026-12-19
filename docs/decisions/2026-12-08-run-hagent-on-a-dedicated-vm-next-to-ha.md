# Run hagent on a dedicated VM next to HA

## Context and Problem Statement

hagent runs as an HA app (add-on) under the HA Supervisor. That gives
three things for free: an access token for HA (`SUPERVISOR_TOKEN`),
discovery of the app by the integration, and the operator UI through HA
Ingress (HA checks the login and forwards the requests).

It also sets hard limits:

- The app shares the memory and CPU of the HA host. Agent workers and
  sandboxes compete with HA itself.
- The app runs with AppArmor and with no privileged mode. A container
  runtime inside the app needs privileged mode or access to the Docker
  socket of the host. A microVM needs `/dev/kvm`, which the app does not
  get by default.
- HA backups hold the app data, so large agent state makes each HA backup
  larger.

The sandbox harness (ADR 2026-12-08 "Add a sandbox harness with a minimal
outer shell") needs a real container or microVM runtime, a package
manager in the sandbox, and disk for version snapshots. The operator
offered (2026-12-08) a dedicated VM on a hypervisor host, on condition
that the integration can talk to it, and chose to move the whole app.

### Terms

| Term | Meaning |
|---|---|
| Standalone install | hagent on a Linux host or VM, not under the HA Supervisor. |
| App install | hagent as an HA app (add-on) under the HA Supervisor. |
| Panel proxy | An HTTP view of the integration in HA Core. HA checks the login of the request, and the view forwards it to the standalone app. |
| Sandbox host | A host where the app can start containers or microVMs. |

## Decision

The live installation moves to a **standalone install** on a dedicated
Linux VM. The whole app moves: the surface and every harness.

- **HA connection.** The app uses the HA WebSocket URL and a long-lived
  access token (`HAGENT_HA_URL`, `HAGENT_HA_TOKEN`, which exist already).
  The token belongs to an HA user that the operator creates for hagent.
- **Integration link.** The operator adds the integration by hand with
  the host, the port and the link secret. The config flow supports this
  already. Supervisor discovery stays for app installs.
- **Operator UI.** The integration registers a **panel proxy**: an HA
  side panel and an authenticated HTTP view that forwards to the app. The
  operator keeps the HA login, the HA phone app and remote access, and
  the VM opens no port to the outside. The app accepts UI and API
  requests only from the integration (link secret) and from the local
  network address that the operator configures.
- **Packaging.** The standalone install runs from the same container
  image as the app install, under a service manager on the VM. The HA app
  packaging stays, for users who run hagent on the HA host with the code
  and pipeline harnesses.
- **Sandbox host.** The sandbox harness needs a sandbox host. An app
  install reports that the harness is not available. The app checks this
  at start and the UI shows it.
- **Backup.** HA backups no longer hold the agent state of a standalone
  install. The operator backs up the VM on the hypervisor. The app keeps
  its own export of the agent definitions and repositories, so a restore
  to a new host is possible without the hypervisor backup.
- **Move of the live agents.** The VM install starts beside the app
  install. Agents move one at a time: the operator turns an agent off on
  the app install after its copy runs on the VM. Two installs never write
  the same HA entities at the same time.

Accepted costs:

- The operator runs and updates one more machine.
- The panel proxy is new integration code, and it must handle
  WebSocket and streamed responses.
- A long-lived HA token on the VM has the same power as the Supervisor
  token had. It needs the same care (no logs, no sandbox access).

## Alternatives Considered

- **Keep the app on the HA host and run only the sandboxes on the VM.**
  Every model, HA and UI call of the sandbox harness then crosses the
  network twice, and the app needs a remote sandbox protocol. It saves
  little: the HA host still runs the app and the code workers.
- **Keep everything on the HA host.** No new machine, but the sandbox
  harness is then limited to bubblewrap with no real init and no
  package-manager state, and agents compete with HA for memory.
- **Open the app port to the network with its own login.** No panel
  proxy, but hagent then needs its own user accounts, and phone and
  remote access need more set-up.

## More Information

- 2026-12-09: the operator dropped the panel proxy. The local network is
  trusted. The standalone install publishes the UI on port 80 of the VM,
  and `ingress.allowed_addresses` lists the local network (CIDR). The UI
  has no login, and HA login and remote access do not apply. TASK-209.2
  is archived. The "open the app port to the network" alternative applies
  without its own login, because the network is trusted.

- ADR 2026-12-08 "Host several agent harnesses behind one surface".
- ADR 2026-12-08 "Add a sandbox harness with a minimal outer shell".
- `docs/link.md` (the link protocol).
- Backlog: TASK-209 and its subtasks.

- 2026-12-18: changed by ADR 2026-12-18 "Run machine agents only" (`2026-12-18-run-machine-agents-only.md`): the HA app packaging goes; the VM install is the only target.
