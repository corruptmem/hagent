- Fix: a connection that starts while the app starts does not hang (TASK-273).
  The integration gives up a link attempt with no answer after 10 seconds. The
  UI gives up a change-event socket that does not open, also in a hidden tab. The
  Quadlet unit `hagent.container` closes the connections that Podman accepted
  before it forwarded the port. To get this step, copy the unit to the host again.
