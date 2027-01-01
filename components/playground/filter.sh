#!/bin/sh
# The filter below each container that has a network with a way out. A home can have a
# real Home Assistant, and this program closes the way to it.
#
#   filter.sh app       the internet, for the egress proxy of the app
#   filter.sh door      only the answers to the person, and no connection of its own
#   filter.sh way-out   only port 443 of the internet, for the model providers
#
# It runs in the container `net`, `door-net` or `way-out-net`, whose network the other
# one uses. The rules are in the kernel, and they look at the address of each packet. So
# they also hold when a name gets another address after a check, and after a restart of
# the other container. That one has no right to change them (CAP_NET_ADMIN).
#
# The other container starts only after this program wrote the file /run/closed
# (compose.yaml).
set -eu
case "$1" in
app) way='ip daddr != @refused accept' ;;
door) way='ct direction reply accept' ;;
way-out) way='ip daddr != @refused tcp dport 443 accept' ;;
*) echo "unknown filter: $1" >&2; exit 1 ;;
esac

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
    oifname "$out" meta nfproto ipv4 $way
    # Also each IPv6 address.
    reject with icmpx admin-prohibited
  }
  # Nothing uses this container as a router.
  chain forward { type filter hook forward priority filter; policy drop; }
}
RULES
touch /run/closed
exec sleep infinity
