- The operator can give a machine agent a list of hosts that its machine can
  reach: the definition field `machine.egress`, with entries as
  `deb.debian.org:443` or `*.example.com:443`. The list is empty by default. The
  programs of the machine use the proxy variables that they have already. Private
  addresses and the networks of the host stay closed, unless the list names the
  IP address. A change applies at once and closes the connections to a removed
  host. A machine that exists gets the proxy with no restart. The Report tab
  shows each web request with its host, result and bytes (TASK-210.39).
