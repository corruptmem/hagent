#!/usr/bin/env bash
# Smoke test of the hagent app image, without HA OS and without a Supervisor.
#
# Steps:
#  1. Package the app folder (scripts/package-app.sh).
#  2. Build the image for linux/amd64, as the Supervisor builds it.
#  3. Start FakeHA in a container from the same image, on a bridge network.
#  4. Start the app with s6 (the normal entry point) on the same network.
#     /data is a Docker volume with an options.json in the shape that the
#     Supervisor writes.
#  5. Check the migrations, sqlite-vec, the UI, the API and the link. The
#     probe runs in the FakeHA container, so each request comes from another
#     container address, as Ingress and the HA Core link do on a real host.
#  6. Simulate an HA restart and check that the app connects again.
#  7. Restart the app container and check that the data stays.
#  8. Stop the app and check the clean exit.
#
# The code sandbox (task-36) needs the app AppArmor profile
# (hagent/apparmor.txt), as on HA OS. On a host with AppArmor, the script
# loads it with "sudo apparmor_parser" and removes it at the end. The app
# container gets the security options of the Supervisor: seccomp=unconfined
# and apparmor=hagent. The sandbox step runs "python -m hagent_app.sandbox"
# in the app container: the probe, the isolation checks and one pandas run.
#
# Usage: spikes/task-21/smoke.sh   (needs Docker; no live HA, no API keys)
# Set KEEP=1 to keep the containers and the volume for inspection.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
image="${IMAGE:-local/hagent:smoke}"
ha="hagent-smoke-ha"
app="hagent-smoke-app"
volume="hagent-smoke-data"
network="hagent-smoke-net"
subnet="${SMOKE_SUBNET:-172.29.250.0/24}"
work="$(mktemp -d)"
profile_loaded=0

cleanup() {
  if [[ "${KEEP:-0}" != "1" ]]; then
    docker rm -f "${app}" "${ha}" >/dev/null 2>&1 || true
    docker volume rm "${volume}" >/dev/null 2>&1 || true
    docker network rm "${network}" >/dev/null 2>&1 || true
  fi
  if [[ "${profile_loaded}" == "1" ]]; then
    sudo apparmor_parser -R "${root}/hagent/apparmor.txt" >/dev/null 2>&1 || true
  fi
  rm -rf "${work}"
}
trap cleanup EXIT

step() { printf '\n== %s\n' "$*"; }
fail() { echo "FAIL $*"; docker logs "${app}" 2>&1 | tail -40; exit 1; }

# Wait until the app log holds the line $1 at least $2 times.
wait_log() {
  local pattern="$1" count="${2:-1}"
  for _ in $(seq 1 90); do
    if [[ "$(docker logs "${app}" 2>&1 | grep -c -- "${pattern}")" -ge "${count}" ]]; then
      return 0
    fi
    sleep 1
  done
  fail "no log line '${pattern}' (${count} times)"
}

step "package and build (linux/amd64)"
"${root}/scripts/package-app.sh" "${work}" >/dev/null
docker build --platform linux/amd64 -q -t "${image}" "${work}/hagent"

docker rm -f "${app}" "${ha}" >/dev/null 2>&1 || true
docker volume rm "${volume}" >/dev/null 2>&1 || true
docker network rm "${network}" >/dev/null 2>&1 || true
docker network create --subnet "${subnet}" "${network}" >/dev/null

step "start FakeHA"
docker run -d --name "${ha}" --platform linux/amd64 --network "${network}" \
  -e PYTHONPATH=/smoke \
  -v "${root}/app/tests/helpers:/smoke/helpers:ro" \
  -v "${root}/spikes/task-21:/smoke/bin:ro" \
  --entrypoint python "${image}" /smoke/bin/fake_ha_server.py >/dev/null

step "write options.json"
# The Supervisor writes /data/options.json from config.yaml. "ingress" is not
# in the app schema: the smoke test adds it, because its requests come from
# the smoke network and not from the Supervisor (172.30.32.2).
docker volume create "${volume}" >/dev/null
docker run --rm -i -v "${volume}:/data" --entrypoint sh "${image}" \
  -c 'cat > /data/options.json' <<JSON
{"log_level": "info",
 "providers": {"genai_prices_auto_update": false,
               "refresh_openrouter_prices": false},
 "link": {"discovery": true},
 "ingress": {"allowed_addresses": ["${subnet}"]}}
JSON

step "AppArmor profile of the app"
# The Supervisor runs every app with seccomp=unconfined, and with the app
# profile when the app ships apparmor.txt.
security=(--security-opt seccomp=unconfined)
if [[ -d /sys/kernel/security/apparmor ]]; then
  if ! sudo -n true 2>/dev/null; then
    echo "FAIL the host has AppArmor: run 'sudo -v' first, so that the script can load hagent/apparmor.txt"
    exit 1
  fi
  sudo apparmor_parser -r -W "${root}/hagent/apparmor.txt"
  profile_loaded=1
  security+=(--security-opt apparmor=hagent)
  echo "PASS loaded the hagent profile"
else
  echo "PASS the host has no AppArmor; the sandbox runs without the profile"
fi

step "start the app (s6)"
# SUPERVISOR_TOKEN is the token variable that the Supervisor sets. FakeHA
# accepts "test-token". HAGENT_HA_URL replaces ws://supervisor/core/websocket.
docker run -d --name "${app}" --platform linux/amd64 --network "${network}" \
  -e SUPERVISOR_TOKEN=test-token \
  -e "HAGENT_HA_URL=ws://${ha}:8123/api/websocket" \
  -e TZ=UTC \
  "${security[@]}" --tmpfs /dev/shm --oom-score-adj 200 \
  -v "${volume}:/data" "${image}" >/dev/null
wait_log "connected to HA"
wait_log "started"
wait_log "the app acts as HA user"
echo "PASS $(docker logs "${app}" 2>&1 | grep -o 'the app acts as HA user .*' | head -1)"

step "migrations"
docker exec "${app}" python -c '
import sqlite3
db = sqlite3.connect("/data/hagent.db")
n = db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
mode = db.execute("PRAGMA journal_mode").fetchone()[0]
print(f"PASS migrations applied={n} journal_mode={mode}")
assert n > 0
' || fail "migrations"
docker exec "${app}" ls /data

step "reference store"
# The image must hold docs/, so that the app builds the built-in reference
# store (task-31.3). A missing document logs an error. The app creates no
# agent itself (TASK-69).
docker exec "${app}" python -c '
import sqlite3, time
db = sqlite3.connect("/data/hagent.db")
# The built-in component writes the store after the HTTP server starts;
# wait for it up to 60 s on a slow or busy host.
query = (
    "SELECT count(*) FROM knowledge_items i JOIN knowledge_stores s "
    "ON s.id = i.store_id WHERE s.builtin = 1 AND i.kind = \"document\"")
for _ in range(120):
    docs = db.execute(query).fetchone()[0]
    if docs > 5:
        break
    time.sleep(0.5)
agents = db.execute(
    "SELECT count(*) FROM agents WHERE deleted_at IS NULL").fetchone()[0]
print(f"PASS reference documents={docs} agents={agents}")
assert docs > 5 and agents == 0
' || fail "reference store"
if docker logs "${app}" 2>&1 | grep -q "reference documents are missing"; then
  fail "the image has no reference documents"
fi

step "sqlite-vec"
docker exec "${app}" python -c '
import sqlite3, sqlite_vec
db = sqlite3.connect(":memory:")
db.enable_load_extension(True)
sqlite_vec.load(db)
print("PASS sqlite-vec", db.execute("SELECT vec_version()").fetchone()[0])
' || fail "sqlite-vec"
if docker logs "${app}" 2>&1 | grep -q "sqlite-vec is not available"; then
  fail "the app did not load sqlite-vec"
fi
echo "PASS the app log has no sqlite-vec warning"

step "code sandbox"
# The image growth: the layer that copies the sandbox root file system.
layer="$(docker history --no-trunc --format '{{.Size}} {{.CreatedBy}}' "${image}" \
  | grep -m1 'sandbox-root' | cut -d' ' -f1)"
root_size="$(docker exec "${app}" du -sm /opt/sandbox-root | cut -f1)"
echo "sandbox root file system ${root_size} MiB (image layer ${layer})"
wait_log "the code sandbox works"
# Package versions (review-36 N3): the image build does not pin them.
docker exec "${app}" sh -c 'dpkg-query -W bubblewrap util-linux keyutils; \
  chroot /opt/sandbox-root dpkg-query -W ripgrep python3 python3-numpy python3-pandas python3-scipy' \
  | sed 's/^/INFO /'
# SmartSearch and the run_command tool need rg in the sandbox root.
docker exec "${app}" chroot /opt/sandbox-root rg --version >/dev/null \
  || fail "rg is missing in the sandbox root"
echo "PASS rg runs in the sandbox root"
# Modes of the data folder (review-36 M2): others may pass through /data
# and read nothing in it.
docker exec "${app}" sh -c 'stat -c "%a %n" /data /data/hagent.db* /data/link_secret /data/scheduler.sqlite* 2>/dev/null' \
  >"${work}/modes.txt"
cat "${work}/modes.txt"
grep -q '^711 /data$' "${work}/modes.txt" || fail "/data is not 0711"
if grep -v ' /data$' "${work}/modes.txt" | grep -qv '^600 '; then
  fail "a data file is readable by other users"
fi
echo "PASS /data is 0711 and every data file is 0600"
docker exec "${app}" python -m hagent_app.sandbox >"${work}/sandbox.json" \
  || { cat "${work}/sandbox.json"; fail "sandbox checks"; }
python3 - "${work}/sandbox.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
for name, check in data["checks"].items():
    print(f"PASS {name}: {check['detail']}")
print(f"PASS science: {data['science']['detail'].strip()} ({data['science']['seconds']} s)")
print(f"PASS scratch run of a rule script: {data['scratch']['detail'].strip()}")
print(f"PASS sandbox mode: {data['status']['mode']}")
PY

step "UI, API and link"
docker exec -e "PROBE_HOST=${app}" "${ha}" python /smoke/bin/probe.py || fail "probe"

step "HA restart"
docker kill -s USR1 "${ha}" >/dev/null
wait_log "connected to HA" 2
echo "PASS the app connected to HA again"

step "app restart keeps the data"
id1="$(docker logs "${app}" 2>&1 | grep -o 'hagent installation [^ ]*' | head -1)"
docker restart "${app}" >/dev/null
wait_log "hagent installation" 2
id2="$(docker logs "${app}" 2>&1 | grep -o 'hagent installation [^ ]*' | tail -1)"
[[ -n "${id1}" && "${id1}" == "${id2}" ]] || fail "installation ID changed"
echo "PASS same ${id2}"
docker exec -e "PROBE_HOST=${app}" "${ha}" python /smoke/bin/probe.py || fail "probe"

step "clean stop"
docker stop "${app}" >/dev/null
code="$(docker inspect -f '{{.State.ExitCode}}' "${app}")"
docker logs "${app}" 2>&1 | tail -5
[[ "${code}" == "0" ]] || fail "exit code ${code}"
echo "PASS exit code 0"

step "app log"
if docker logs "${app}" 2>&1 | grep -E "ERROR|Traceback"; then
  fail "the app log holds errors"
fi
echo "PASS no ERROR or Traceback lines"

echo
echo "smoke test passed"
