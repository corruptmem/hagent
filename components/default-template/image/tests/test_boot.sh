#!/bin/sh
# Start a machine from machine.tar.xz in Incus, with a fake hagent and no
# network, and wait for the answer of the agent.
#
# image/tests/test_boot.sh [tar file]
#
# It needs Incus with a storage pool "default", and root or the group
# incus-admin. It makes one image and one container, and removes both.
#
# NESTING=true sets security.nesting. An Ubuntu host needs it: its AppArmor
# rules stop the services of systemd 257 without it. A Debian host does not.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
tar=$(realpath "${1:-$here/../out/machine.tar.xz}")
name=hagent-image-test
work=$(mktemp -d)

clean() {
    incus delete --force "$name" > /dev/null 2>&1 || true
    incus image delete "$name" > /dev/null 2>&1 || true
    rm -r "$work"
}
trap clean EXIT
fail() {
    echo "FAIL $1" >&2
    incus exec "$name" -- journalctl --no-pager -n 40 >&2 || true
    # A user that is not root must be able to read the system.
    incus exec "$name" -- stat -c '%A %U %n' / /etc /etc/passwd /usr >&2 || true
    incus exec "$name" --user 65534 -- cat /etc/hostname >&2 || true
    incus exec "$name" -- cat /proc/self/mountinfo >&2 || true
    journalctl --no-pager -k --grep 'apparmor="DENIED"' -n 15 >&2 || true
    exit 1
}
run() { incus exec "$name" -- "$@"; }

# hagent writes the metadata of the image. This is a small copy of it.
cat > "$work/metadata.yaml" <<META
architecture: x86_64
creation_date: 1
templates:
  /etc/hostname:
    when: [create, copy]
    template: hostname.tpl
META
mkdir "$work/templates"
echo '{{ instance.name }}' > "$work/templates/hostname.tpl"
tar -C "$work" -cJf "$work/meta.tar.xz" metadata.yaml templates

echo "import and start"
incus image import "$work/meta.tar.xz" "$tar" --alias "$name"
incus init "$name" "$name" --no-profiles --storage default \
    -c limits.memory=1024MiB -c limits.processes=1000 \
    -c security.nesting="${NESTING:-false}"
printf 'TEST_OF_ENV=arrived\n' > "$work/env"
printf '#!/bin/sh\necho the tool of hagent\n' > "$work/hagent-cli"
incus file push --mode 0644 "$work/env" "$name/hagent/run/env"
incus file push --mode 0755 "$work/hagent-cli" "$name/hagent/bin/hagent-cli"
incus start "$name"
# systemd-run needs the system bus, which comes a moment after the start.
i=0
until run busctl status > /dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || fail "no system bus after 60 tries"
    sleep 0.5
done
run mkdir -p /run/fakes
incus file push "$here/fake_hagent.py" "$here/../../agentd/tests/fake_channel.py" \
    "$here/../../agentd/tests/fake_provider.py" "$name/run/fakes/"
run systemd-run --quiet --unit=fake-hagent \
    /srv/agent/.venv/bin/python /run/fakes/fake_hagent.py

echo "wait for the answer"
i=0
until run cat /run/fake-hagent.json 2> /dev/null | grep -q '"item": "acked"'; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || fail "no answer after 60 tries"
    sleep 1
done
run cat /run/fake-hagent.json > "$work/result.json"
python3 - "$work/result.json" <<'PY' || fail "the wrong answer"
import json, sys

found = json.load(open(sys.argv[1]))
steps = [m for m in found["messages"] if m.get("kind") == "step"]
texts = [m for m in found["messages"] if m.get("kind", "text") == "text"]
print("steps:", [m["text"] for m in steps], "answer:", [m["text"] for m in texts])
assert steps, "no step of the shell tool"
assert steps[0]["text"] == "Read the sensor"
assert texts and texts[-1]["state"] == "final" and texts[-1]["text"]
PY

echo "check the system"
state=$(run systemctl is-system-running --wait || true)
[ "$state" = running ] || { run systemctl --failed --no-pager; fail "the system is $state"; }
[ "$(run systemctl show -P NRestarts agentd)" = 0 ] || fail "the agent restarted"
# The agent works in its own repository, and its logs do not show there.
run ls /srv/agent/.pydantic-ai-harness/shell | grep -q . || fail "no log of the command"
run tmux new-session -d -s test 'read line; echo "got $line"'
run tmux send-keys -t test hello Enter
sleep 1
run tmux capture-pane -p -t test | grep -q "got hello" || fail "tmux does not work"
run tmux kill-server
[ "$(run hostname)" = "$name" ] || fail "the wrong name of the machine"
[ "$(run bash -lc 'echo $TEST_OF_ENV; hagent-cli')" = "arrived
the tool of hagent" ] || fail "a login shell lacks the variables or hagent-cli"
run sh -c 'tr "\0" "\n" < /proc/$(systemctl show -P MainPID agentd)/environ' |
    grep -qx TEST_OF_ENV=arrived || fail "the service lacks the variables"
[ "$(run stat -c %a /var/lib/agentd)" = 700 ] || fail "the state folder is open"
[ -z "$(run git -C /srv/agent status --porcelain)" ] || fail "the repository changed"
[ "$(run cat /etc/machine-id | wc -c)" -gt 30 ] || fail "no machine ID"
echo "boot: ok"
