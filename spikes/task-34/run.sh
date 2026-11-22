#!/usr/bin/env bash
# Spike task-34: run the sandbox probe in containers with the Supervisor
# settings for an app. Needs local Docker, AppArmor on the host and sudo
# (to load and unload the AppArmor profile). Writes result.json next to
# this file.
#
# The container settings copy what supervisor/docker/app.py run() passes
# (see README.md for the sources):
# - security_opt: seccomp=unconfined (docker/interface.py), plus
#   apparmor=<slug> when the app ships apparmor.txt. Without apparmor.txt,
#   Docker applies its docker-default profile.
# - no extra capabilities (config.yaml has no "privileged" key).
# - tmpfs on /dev/shm, oom_score_adj=200, init false (the image /init runs).
# - the hassio network 172.30.32.0/23 (DOCKER_IPV4_NETWORK_MASK in
#   supervisor/const.py), with "supervisor" and "hassio" host names for
#   172.30.32.2 (docker/network.py). HA Core listens on the gateway,
#   172.30.32.1:8123. These are Supervisor defaults.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
image=hagent-spike-app
net=hagent-spike
profile=hagent
listener_pid=""
tmp=$(mktemp -d)

cleanup() {
    docker rm -f hagent-spike-supervisor >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    [ -n "$listener_pid" ] && kill "$listener_pid" 2>/dev/null || true
    sudo apparmor_parser -R "$here/apparmor.txt" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT

docker build -q -t "$image" "$here" >/dev/null
docker build -q --target rootfs -t hagent-spike-rootfs "$here" >/dev/null

docker network create --subnet 172.30.32.0/23 --gateway 172.30.32.1 "$net" >/dev/null
# A fake Supervisor that answers GET /ping.
docker run -d --rm --name hagent-spike-supervisor --network "$net" \
    --ip 172.30.32.2 --entrypoint python "$image" -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
http.server.HTTPServer(("0.0.0.0", 80), H).serve_forever()
' >/dev/null
# A fake HA Core on the gateway address (the Docker host).
python3 -m http.server 8123 --bind 172.30.32.1 >/dev/null 2>&1 &
listener_pid=$!
sleep 1

sudo apparmor_parser -r -W "$here/apparmor.txt"

run_probe() {
    # $1: AppArmor option, $2: probe mode, rest: extra docker options.
    local apparmor=$1 mode=$2
    shift 2
    local opts=(--rm --network "$net"
        --add-host supervisor:172.30.32.2 --add-host hassio:172.30.32.2
        --security-opt seccomp=unconfined
        --tmpfs /dev/shm --oom-score-adj 200
        -e SUPERVISOR_TOKEN=fake-supervisor-token
        -v /data)
    [ -n "$apparmor" ] && opts+=(--security-opt "apparmor=$apparmor")
    # with-contenv, as the app service run script does
    # (hagent/rootfs/etc/s6-overlay/s6-rc.d/hagent/run).
    docker run "${opts[@]}" "$@" "$image" \
        /command/with-contenv python /probe/probe.py "$mode" 2>/dev/null \
        | sed -n '/^PROBE-RESULT$/{n;p;}'
}

echo "variant: docker-default AppArmor (no apparmor.txt)" >&2
run_probe "" quick >"$tmp/default.json"
echo "variant: app AppArmor profile" >&2
run_probe "$profile" full >"$tmp/custom.json"
echo "variant: app AppArmor profile, Supervisor reduced capabilities" >&2
run_probe "$profile" full \
    --cap-drop NET_RAW --cap-drop AUDIT_WRITE --cap-drop MKNOD --cap-drop SETFCAP \
    >"$tmp/reduced.json"

echo "variant: app AppArmor profile, 1 GiB container memory (test only)" >&2
run_probe "$profile" oom --memory 1g --memory-swap 1g >"$tmp/oom.json"

# The Supervisor renames the profile to the app slug (adjust_profile in
# supervisor/utils/apparmor.py). A local app has the slug local_hagent.
sed 's/^profile hagent /profile local_hagent /' "$here/apparmor.txt" >"$tmp/renamed.txt"
sudo apparmor_parser -r -W "$tmp/renamed.txt"
echo "variant: renamed profile local_hagent" >&2
run_probe local_hagent rename >"$tmp/renamed.json"
sudo apparmor_parser -R "$tmp/renamed.txt"

rootfs_mib=$(docker run --rm --entrypoint du hagent-spike-rootfs -sxm / | cut -f1)
rootfs_gzip=$(docker save hagent-spike-rootfs | gzip -c | wc -c)
slim_gzip=$(docker save debian:trixie-slim | gzip -c | wc -c)
bwrap_kib=$(docker run --rm --entrypoint dpkg-query "$image" -Wf '${Installed-Size}' bubblewrap)

python3 - "$here/result.json" "$tmp" <<EOF
import json, pathlib, subprocess, sys
def j(name):
    text = (pathlib.Path(sys.argv[2]) / name).read_text()
    return json.loads(text) if text.strip() else None
out = {
    "host_kernel": subprocess.run(["uname", "-r"], capture_output=True, text=True).stdout.strip(),
    "docker": subprocess.run(["docker", "version", "-f", "{{.Server.Version}}"], capture_output=True, text=True).stdout.strip(),
    "variants": {
        "docker_default_apparmor": j("default.json"),
        "app_apparmor_profile": j("custom.json"),
        "app_apparmor_profile_reduced_caps": j("reduced.json"),
        "app_apparmor_profile_memory_limit_test_only": j("oom.json"),
        "renamed_profile_local_hagent": j("renamed.json"),
    },
    "size": {
        "rootfs_uncompressed_mib": int("$rootfs_mib"),
        "rootfs_image_gzip_bytes": int("$rootfs_gzip"),
        "debian_trixie_slim_gzip_bytes": int("$slim_gzip"),
        "bubblewrap_installed_kib": int("$bwrap_kib"),
    },
}
with open(sys.argv[1], "w") as f:
    json.dump(out, f, indent=2)
    f.write("\n")
EOF
echo "wrote $here/result.json" >&2
