#!/bin/bash
# Usage: quota_fill.sh <pool> <runs> [limit]. Run on the host as root.
# Each run: create a machine with a root disk limit (default 2GiB), take a
# snapshot, fill the disk as root in the machine with 2x the limit of random
# data, restore the snapshot, and delete the machine of the run before. The
# script logs the bytes that passed and the quota state of the pool. It
# also stops and starts the full machine, and grows the disk by 64 MiB when
# the start fails.
set -u
exec </dev/null  # incus snapshot create reads YAML from a non-terminal stdin
P=$1 RUNS=$2 LIMIT=${3:-2GiB} IMG=debian13
DRIVER=$(incus storage show "$P" | awk '/^driver:/{print $2}')
MNT=/var/lib/incus/storage-pools/$P
LIMIT_B=$(numfmt --from=iec-i "${LIMIT%B}")
log() { echo "[$(date -u +%H:%M:%S)] $*"; }
ready() { until incus exec "$1" -- systemctl is-system-running --wait >/dev/null 2>&1 </dev/null; do sleep 0.2; done; }
qstate() {
  if [ "$DRIVER" = btrfs ]; then
    out=$(btrfs qgroup show "$MNT" 2>&1 >/dev/null)
    log "qgroup state: ${out:-consistent (no warning)}"
  else
    log "zpool: $(zpool list -H -o name,alloc,free,health "$(incus storage get "$P" zfs.pool_name)")"
  fi
  dmesg | grep -iE 'qgroup|btrfs.*(warn|error)|zfs' | tail -3 | sed 's/^/  dmesg: /'
}
use() {
  if [ "$DRIVER" = btrfs ]; then
    id=$(btrfs subvolume show "$MNT/containers/$1" | awk '/Subvolume ID/{print $3}')
    btrfs qgroup show -re --raw "$MNT" | awk -v q="0/$id" '$1==q{print "referenced="$2" exclusive="$3" max_rfer="$4" max_excl="$5}'
  else
    zfs get -Hp -o property,value used,referenced,quota,refquota "$(incus storage get "$P" zfs.pool_name)/containers/$1" | tr '\n' ' '
  fi
}
prev=""
for i in $(seq 1 "$RUNS"); do
  m=q$i
  log "run $i: create $m on $P ($DRIVER), root size $LIMIT"
  incus init $IMG "$m" -s "$P" -q -c limits.memory=512MiB -c security.idmap.isolated=true -d root,size="$LIMIT" </dev/null >/dev/null
  incus start "$m"; ready "$m"
  log "limit on host: $(use "$m")"
  log "df in machine: $(incus exec "$m" -- df -B1 --output=size,used,avail / | tail -1)"
  incus snapshot create "$m" s0
  log "fill: $((2 * LIMIT_B)) random bytes as root"
  res=$(incus exec "$m" -- sh -c "head -c $((2 * LIMIT_B)) /dev/urandom > /root/fill 2>/tmp/err; rc=\$?; sync; echo rc=\$rc size=\$(stat -c %s /root/fill) err=\$(cat /tmp/err)")
  log "fill result: $res"
  written=$(echo "$res" | sed -n 's/.*size=\([0-9]*\).*/\1/p')
  log "bytes written: $written, limit: $LIMIT_B, over the limit: $((written - LIMIT_B))"
  log "use on host after fill: $(use "$m")"
  qstate
  # Stop and start while the disk is full, as the outer shell would.
  out=$(incus stop "$m" 2>&1); log "stop when full: rc=$? ${out//$'\n'/ }"
  out=$(incus start "$m" 2>&1); rc=$?; log "start when full: rc=$rc ${out//$'\n'/ }"
  if [ $rc -ne 0 ]; then
    incus config device set "$m" root size="$((LIMIT_B + 64 * 1048576))"
    out=$(incus start "$m" 2>&1); log "start after +64MiB: rc=$? ${out//$'\n'/ }"
  fi
  incus exec "$m" -- rm -f /root/fill; incus stop -f "$m"
  incus config device set "$m" root size="$LIMIT"
  t=$(date +%s%N); out=$(incus snapshot restore "$m" s0 2>&1); log "restore s0: rc=$? $(( ($(date +%s%N) - t) / 1000000 )) ms ${out//$'\n'/ }"
  incus start "$m"
  log "after restore, use: $(use "$m")"
  if [ -n "$prev" ]; then incus delete -f "$prev"; log "deleted $prev"; fi
  qstate
  prev=$m
done
incus delete -f "$prev"; log "deleted $prev"
qstate
