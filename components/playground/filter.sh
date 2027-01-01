#!/bin/sh
# The filter below the app. The app has the way to the internet for its egress proxy, and
# a home can have a real Home Assistant. This program closes each other way.
#
# It runs in the container `net`, whose network the app uses. The rules are in the kernel,
# and they look at the address of each packet. So they also hold when a name gets another
# address after a check. The app has no right to change them (CAP_NET_ADMIN).
#
# The app starts only after this program wrote the file /run/closed (compose.yaml).
set -eu

# The container has two networks. Only the one with the way out has a default route.
out=$(ip -4 -o route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p')
[ -n "$out" ] || { echo "no network with a way out" >&2; exit 1; }

# Each address that is not on the internet (the registries of IANA), and the networks of
# this computer (play.py): a home can have a public address.
nft --file - <<RULES
table inet playground
delete table inet playground
table inet playground {
  set refused {
    type ipv4_addr; flags interval; auto-merge
    elements = {
      0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16,
      172.16.0.0/12, 192.0.0.0/24, 192.0.2.0/24, 192.88.99.0/24, 192.168.0.0/16,
      198.18.0.0/15, 198.51.100.0/24, 203.0.113.0/24, 224.0.0.0/3${PLAYGROUND_REFUSED:+, $PLAYGROUND_REFUSED}
    }
  }
  chain output {
    type filter hook output priority filter; policy drop;
    oifname "lo" accept
    # The containers of the playground. This network has no way out.
    oifname != "$out" meta nfproto ipv4 accept
    oifname "$out" meta nfproto ipv4 ip daddr != @refused accept
    # Also each IPv6 address.
    reject with icmpx admin-prohibited
  }
  # Nothing uses this container as a router.
  chain forward { type filter hook forward priority filter; policy drop; }
}
RULES
touch /run/closed
exec sleep infinity
