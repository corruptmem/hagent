#!/bin/sh
# Run as root inside a machine: what can it see of the host and other machines?
echo "uid_map: $(cat /proc/self/uid_map | tr -s ' ')"
echo "processes visible: $(ls -d /proc/[0-9]* | wc -l)"
echo "meminfo MemTotal: $(grep MemTotal /proc/meminfo)"
echo "mounts: $(wc -l < /proc/self/mountinfo); host paths in mountinfo: $(grep -cE 'incus|lxc|containers' /proc/self/mountinfo)"
echo "block devices: $(ls /sys/block 2>/dev/null | tr '\n' ' ')"
echo "net ifaces: $(ls /sys/class/net | tr '\n' ' ')"
mknod /tmp/sda b 8 0 2>/dev/null && { dd if=/tmp/sda bs=512 count=1 of=/dev/null 2>/dev/null && echo "raw disk read: ALLOWED" || echo "mknod ok, raw disk read: refused"; rm -f /tmp/sda; } || echo "mknod block device: refused"
mount -t proc proc /mnt 2>/dev/null && { echo "mount proc: allowed (own ns)"; umount /mnt; } || echo "mount proc: refused"
echo "capabilities: $(grep CapEff /proc/self/status)"
cat /sys/kernel/security/apparmor/profiles 2>/dev/null | head -2 || true
echo "apparmor label: $(cat /proc/self/attr/current 2>/dev/null)"
echo "kernel keyring/modules: $(modprobe -n dummy 2>&1 | head -1)"
