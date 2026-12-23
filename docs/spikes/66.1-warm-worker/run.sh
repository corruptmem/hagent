#!/usr/bin/env bash
# Spike task-66.1: build the images and run the measurements. Needs local
# Docker, AppArmor on the host and sudo (to load hagent/apparmor.txt).
# Writes results/*.json next to this file.
#
# The containers copy the Supervisor settings of spike task-34:
# seccomp=unconfined, apparmor=hagent, /dev/shm tmpfs, oom_score_adj=200.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
app_image=local/hagent:spike-66.1
image=local/hagent:spike-66.1-bench
out="$here/results"
build=$(mktemp -d)
load_name=hagent-spike-66-1-load

cleanup() {
    docker rm -f "$load_name" >/dev/null 2>&1 || true
    sudo apparmor_parser -R "$root/hagent/apparmor.txt" >/dev/null 2>&1 || true
    rm -r "$build"
}
trap cleanup EXIT

if [ "${SKIP_BUILD:-}" != 1 ]; then
    "$root/scripts/package-app.sh" "$build" >/dev/null
    docker build -q -t "$app_image" "$build/hagent" >/dev/null
    docker build -q -t "$image" --build-arg APP_IMAGE="$app_image" "$here" >/dev/null
fi
sudo apparmor_parser -r -W "$root/hagent/apparmor.txt"
mkdir -p "$out"

bench_one() {
    # $1: result name, $2: extra docker options (one word list), rest: bench args.
    local name=$1 opts=$2
    shift 2
    echo "run: $name" >&2
    # shellcheck disable=SC2086 # opts is a word list on purpose
    # --init: a PID 1 that reaps orphans, as s6 does in the app image.
    # Without it, the inner bwrap of each stopped worker stays a zombie
    # and counts toward RLIMIT_NPROC of the outer UID.
    docker run --rm --init --security-opt seccomp=unconfined \
        --security-opt apparmor=hagent --tmpfs /dev/shm --oom-score-adj 200 \
        -v "$here/bench:/spike:ro" $opts \
        --entrypoint /opt/venv/bin/python "$image" /spike/bench.py "$@" \
        | sed -n '/^BENCH-RESULT$/{n;p;}' >"$out/$name.json"
}

load_other() {
    # Busy loops in a second container on the same CPUs (HA Core's place).
    docker run -d --rm --name "$load_name" --cpuset-cpus "$1" \
        --entrypoint /bin/sh "$image" -c \
        'for i in $(seq '"$2"'); do (while :; do :; done) & done; wait' >/dev/null
    docker inspect -f '{{.State.Running}}' "$load_name" | grep -q true
    sleep 2
    docker stats --no-stream --format 'load container CPU: {{.CPUPerc}}' "$load_name" >&2
}

small="--cpuset-cpus 0-1"
# ONLY=name1,name2 runs only these measurements.
bench() {
    if [ -n "${ONLY:-}" ] && [[ ",$ONLY," != *",$1,"* ]]; then return; fi
    bench_one "$@"
}

bench probe "" probe
bench start "$small" start --repeat 10
bench latency_6cpu "" latency --n 1000
bench latency_small "$small" latency --n 1000
bench latency_event "$small" latency --n 1000 --payload event
bench latency_event_sampled "$small" latency --n 1000 --payload event --sample-cpu
bench calls "$small" calls
bench cpu "$small" cpu --repeat 30
bench latency_load_same_idle "$small" latency --n 1000 --load-local 2 --budget 120
bench latency_load_same_nice "$small" latency --n 1000 --load-local 2 --budget 120 --nice-only
# A handler with 10 ms of CPU work: idle, then under the same load.
bench burn_idle "$small" latency --n 200 --burn-ms 10
bench burn_load_same_idle "$small" latency --n 200 --burn-ms 10 --load-local 2 --budget 120
bench burn_load_same_nice "$small" latency --n 200 --burn-ms 10 --load-local 2 --budget 120 --nice-only
# One busy loop: the app keeps one of the two CPUs busy.
bench burn_load_same_1_idle "$small" latency --n 200 --burn-ms 10 --load-local 1 --budget 120
# Other nice values without SCHED_IDLE, under the full load.
bench burn_load_same_nice10 "$small" latency --n 200 --burn-ms 10 --load-local 2 --budget 120 --nice-only --nice 10
bench burn_load_same_nice5 "$small" latency --n 200 --burn-ms 10 --load-local 2 --budget 120 --nice-only --nice 5
bench burn_load_same_nice0 "$small" latency --n 200 --burn-ms 10 --load-local 2 --budget 120 --nice-only --nice 0
if [ -z "${ONLY:-}" ] || [[ "$ONLY" == *other* ]]; then load_other 0-1 2; fi
bench latency_load_other_idle "$small" latency --n 1000 --budget 120
bench latency_load_other_nice "$small" latency --n 1000 --budget 120 --nice-only
bench burn_load_other_idle "$small" latency --n 200 --burn-ms 10 --budget 120
# Work rate of the other container against a busy worker (review F2). The
# bench container reads the cpu.stat of the other container.
if [ -z "${ONLY:-}" ] || [[ "$ONLY" == *other* ]]; then
    load_id=$(docker inspect -f '{{.Id}}' "$load_name")
    load_stat=/sys/fs/cgroup/system.slice/docker-$load_id.scope/cpu.stat
    stat_opt="-v $load_stat:/load-cpu.stat:ro"
    u0=$(awk '$1=="usage_usec"{print $2}' "$load_stat")
    sleep 10
    u1=$(awk '$1=="usage_usec"{print $2}' "$load_stat")
    awk -v a="$u0" -v b="$u1" 'BEGIN{printf "{\"other_cpus_used\": %.3f, \"worker\": null}\n", (b - a) / 1e7}' >"$out/rate_other_alone.json"
fi
for v in idle:"" nice19:"--nice-only" nice10:"--nice-only --nice 10" nice5:"--nice-only --nice 5" nice0:"--nice-only --nice 0"; do
    # shellcheck disable=SC2086 # the options are word lists on purpose
    bench "rate_other_${v%%:*}" "$small ${stat_opt:-}" latency --n 1500 --burn-ms 10 --budget 120 \
        --other-cpu-stat /load-cpu.stat ${v#*:}
done
# The app container wants all CPUs: two busy loops and a nice-0 worker.
# This tests the cap of the cgroup weights.
# shellcheck disable=SC2086 # the options are word lists on purpose
bench rate_other_cap "$small ${stat_opt:-}" latency --n 200 --burn-ms 10 --budget 60 \
    --load-local 2 --nice-only --nice 0 --other-cpu-stat /load-cpu.stat
docker rm -f "$load_name" >/dev/null 2>&1 || true
bench memory "" memory
# Thread counts on 1 CPU (review F11). The host has 6 CPUs.
bench memory_1cpu "--cpuset-cpus 0" memory
bench disk "--tmpfs /data:size=256m" disk
bench eof "$small" eof
echo "results in $out" >&2
