#!/bin/sh
# Run as root inside a machine. Tries to raise or escape its own limits.
echo "cgroup: $(cat /proc/self/cgroup)"
echo "memory.max=$(cat /sys/fs/cgroup/memory.max) pids.max=$(cat /sys/fs/cgroup/pids.max) cpuset=$(cat /sys/fs/cgroup/cpuset.cpus.effective 2>/dev/null) nproc=$(nproc)"
for f in memory.max pids.max cpu.max cpuset.cpus; do
  if echo max > /sys/fs/cgroup/$f 2>/dev/null; then echo "WRITE $f: allowed -> now $(cat /sys/fs/cgroup/$f)"; else echo "WRITE $f: refused"; fi
done
# Child cgroup with a higher limit, then allocate past the parent limit.
mkdir -p /sys/fs/cgroup/escape && echo "+memory" > /sys/fs/cgroup/cgroup.subtree_control 2>/dev/null
echo 4G > /sys/fs/cgroup/escape/memory.max 2>/dev/null && echo "child memory.max=$(cat /sys/fs/cgroup/escape/memory.max)"
sh -c 'echo $$ > /sys/fs/cgroup/escape/cgroup.procs; exec python3 -c "
b=[]
try:
    for i in range(1200): b.append(bytearray(1<<20))
    print(\"allocated\", len(b), \"MiB\")
except MemoryError: print(\"MemoryError at\", len(b), \"MiB\")
"'
echo "alloc exit=$? (137 = OOM kill)"
rmdir /sys/fs/cgroup/escape 2>/dev/null
# Process limit: start sleepers until fork fails.
python3 - <<'PY'
import os, signal
pids = []
try:
    for _ in range(2000):
        p = os.fork()
        if p == 0:
            signal.pause(); os._exit(0)
        pids.append(p)
except OSError as e:
    print("fork failed after", len(pids), "children:", e.strerror)
for p in pids: os.kill(p, 9)
for p in pids: os.waitpid(p, 0)
PY
# Other escapes.
ulimit -n 1048576 2>/dev/null && echo "ulimit raise allowed (in-namespace only)"
echo 1 > /proc/sys/vm/drop_caches 2>/dev/null && echo "drop_caches: allowed" || echo "drop_caches: refused"
ls /dev | tr '\n' ' '; echo
[ -e /dev/kvm ] && echo "/dev/kvm visible" || echo "/dev/kvm absent"
dmesg 2>&1 | head -1
