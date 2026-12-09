#!/bin/sh
# Run inside a machine with a bridged NIC. $1 = host LAN address, $2 = bridge address.
curl -s -m3 -o /dev/null -w "host LAN :8099 -> %{http_code}\n" "http://$1:8099/"
curl -s -m3 -o /dev/null -w "public 1.1.1.1:80 -> %{http_code}\n" http://1.1.1.1/
getent hosts deb.debian.org >/dev/null && echo "dns: resolves" || echo "dns: blocked"
ping -c1 -W2 "$2" >/dev/null 2>&1 && echo "ping bridge: ok" || echo "ping bridge: blocked"
out=$(timeout 3 bash -c "exec 3<>/dev/tcp/$2/3129; head -1 <&3" 2>/dev/null); echo "allowed port 3129 -> ${out:-fail}"
out=$(timeout 3 bash -c "exec 3<>/dev/tcp/$2/53 && echo open" 2>/dev/null); echo "bridge tcp/53 -> ${out:-closed}"
