#!/bin/bash
# Usage: bench_incus.sh <image-alias> <ct|vm> <count>. Run on the host as root.
# Creates machines m1..mN with no NIC, times cold start (create+boot to
# "systemctl is-system-running --wait"), warm start (stop+start), then idle memory.
set -u
IMG=$1 KIND=$2 N=$3
VMFLAG=""; [ "$KIND" = vm ] && VMFLAG="--vm"
ms() { echo $(( ($(date +%s%N) - $1) / 1000000 )); }
ready() { until incus exec "$1" -- systemctl is-system-running --wait >/dev/null 2>&1 </dev/null; do sleep 0.2; done; }
free_before=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
T=$(date +%s%N)
for i in $(seq 1 "$N"); do
  ( t=$(date +%s%N)
    incus init "$IMG" "m$i" $VMFLAG -q -c limits.memory=512MiB -c limits.cpu.allowance=50ms/100ms \
      -c security.idmap.isolated=true -d root,size=8GiB </dev/null >/dev/null 2>&1
    incus start "m$i" </dev/null; ready "m$i"; echo "cold m$i $(ms "$t") ms" ) &
done
wait; echo "cold all $N: $(ms "$T") ms"
sleep 60
free_after=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
echo "host MemAvailable drop for $N machines after 60 s idle: $(( (free_before - free_after) / 1024 )) MiB"
for i in $(seq 1 "$N"); do
  if [ "$KIND" = ct ]; then
    cg=/sys/fs/cgroup/lxc.payload.m$i
    echo "m$i memory.current=$(( $(cat $cg/memory.current) / 1048576 )) MiB anon=$(( $(awk '/^anon /{print $2}' $cg/memory.stat) / 1048576 )) MiB file=$(( $(awk '/^file /{print $2}' $cg/memory.stat) / 1048576 )) MiB"
  else
    pid=$(cat /run/incus/m$i/qemu.pid 2>/dev/null || pgrep -f "qemu.*-name m$i" | head -1)
    echo "m$i qemu RSS=$(( $(awk '/^Rss:/{s+=$2} END{print s}' /proc/$pid/smaps_rollup) / 1024 )) MiB PSS=$(( $(awk '/^Pss:/{s+=$2} END{print s}' /proc/$pid/smaps_rollup) / 1024 )) MiB"
  fi
done
t=$(date +%s%N); incus stop m1 </dev/null; echo "stop m1 $(ms "$t") ms"
t=$(date +%s%N); incus start m1 </dev/null; ready m1; echo "warm m1 $(ms "$t") ms"
