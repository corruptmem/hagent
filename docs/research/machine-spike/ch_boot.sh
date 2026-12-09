#!/bin/bash
# Usage: ch_boot.sh <name> <disk.img> [extra disk, read-only]. Run as root on the host.
# Boots one Cloud Hypervisor microVM with no NIC, a hybrid vsock (host UNIX
# socket <dir>/<name>.vsock), a virtiofs share of /srv/spike/bin, and waits
# for SPIKE-READY on the serial log. Prints the boot time.
set -eu
N=$1 IMG=$2 EXTRA=${3:-}
for u in spike-ch-$N spike-vfs-$N spike-chan-$N; do systemctl stop "$u" 2>/dev/null || true; systemctl reset-failed "$u" 2>/dev/null || true; done
D=/run/hagent-spike/ch; mkdir -p "$D"; rm -f "$D/$N".*
K=$(ls /srv/spike/ch/rootfs/boot/vmlinuz-* | head -1); I=$(ls /srv/spike/ch/rootfs/boot/initrd.img-* | head -1)
systemd-run -q --unit "spike-vfs-$N" /usr/libexec/virtiofsd --socket-path="$D/$N.vfs" --shared-dir=/srv/spike/bin --readonly --sandbox=namespace
# Channel: the guest connects to vsock CID 2 port 5000; Cloud Hypervisor
# connects that to the host UNIX socket <vsock>_5000.
systemd-run -q --unit "spike-chan-$N" python3 /srv/spike/channel_test_server.py "$D/$N.vsock_5000"
sleep 0.5
DISKS=(--disk "path=$IMG,image_type=raw")
[ -n "$EXTRA" ] && DISKS=(--disk "path=$IMG,image_type=raw" "path=$EXTRA,image_type=raw,readonly=on")
T0=$(date +%s%N)
systemd-run -q --unit "spike-ch-$N" -p MemoryMax=600M /srv/spike/ch/cloud-hypervisor \
  --kernel "$K" --initramfs "$I" --cmdline "console=ttyS0 root=/dev/vda rw quiet systemd.show_status=0" \
  "${DISKS[@]}" --cpus boot=1 --memory size=512M,shared=on \
  --vsock "cid=3,socket=$D/$N.vsock" --fs "tag=hagent,socket=$D/$N.vfs" \
  --serial "file=$D/$N.serial" --console off --api-socket "path=$D/$N.api"
until grep -q SPIKE-READY "$D/$N.serial" 2>/dev/null; do sleep 0.1; done
echo "$N ready $(( ($(date +%s%N) - T0) / 1000000 )) ms"
