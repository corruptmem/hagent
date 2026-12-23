- New setting `machine.egress_refused_networks` (Settings, Machine agents,
  Network): more networks that the egress proxy refuses for each machine
  agent, for example the public address of the router, the other IPv6
  networks of the home or an own NAT64 prefix. The proxy refuses each address
  in them after the DNS answer, also for a listed name. A change applies at
  once and closes the open connections to such an address. An IP address on
  the list of an agent still opens that address. Only the operator changes
  the setting.
