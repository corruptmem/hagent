#!/bin/sh
# The part of update-agent.sh that runs in the machine, as root. The first
# argument is the phase. Each phase can run again after a failure.
set -eu

# A test sets another root.
root=${HAGENT_UPDATE_ROOT:-}
lib=$root/usr/local/lib/hagent-agent
stage=$root/usr/local/lib/hagent-agent.new
previous=$root/usr/local/lib/hagent-agent.old
etc=$root/etc/hagent-agent
settings=$root/etc/default/hagent-agent
unit=$root/etc/systemd/system/hagent-agent.service
image=$root/etc/hagent-image
link=$root/root/AGENTS.md

fail() {
    echo "update-agent: $*" >&2
    exit 1
}

# Keep the file $1 in the folder $3, before the file $2 replaces it. The
# first copy stays: it is the file from before the update.
keep() {
    [ -e "$1" ] || return 0
    kept=$3/$(basename "$1")
    if [ ! -e "$kept" ]; then
        cp -p "$1" "$kept"
    elif ! cmp -s "$1" "$kept" && ! cmp -s "$1" "$2"; then
        cp -p "$1" "$kept.$(date -u +%Y%m%dT%H%M%SZ)"
    fi
}

# Put the file $1 at $2 with an atomic rename.
put() {
    install -m 0644 "$1" "$2.tmp"
    mv -f "$2.tmp" "$2"
}

# The settings that stay: each variable of the machine, without the port of
# the AG-UI server.
old_settings() {
    [ -e "$settings" ] || return 0
    grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$settings" | grep -v '^HAGENT_AGENT_PORT=' || true
}

# The new settings file $1 with the values of the machine.
merged_settings() {
    old_settings > "$stage/settings.old"
    awk -F= -v old="$stage/settings.old" '
        BEGIN {
            while ((getline line < old) > 0) {
                name = substr(line, 1, index(line, "=") - 1)
                if (!(name in value)) order[++count] = name
                value[name] = line
            }
        }
        /^[A-Za-z_][A-Za-z0-9_]*=/ && ($1 in value) {
            print value[$1]
            used[$1] = 1
            next
        }
        { print }
        END {
            for (i = 1; i <= count; i++)
                if (!(order[i] in used)) print value[order[i]]
        }
    ' "$1"
}

phase_version() {
    sed -n 's/^IMAGE_VERSION=//p' "$image"
}

# Checks with no change.
phase_plan() {
    [ -d "$lib" ] || [ -d "$previous" ] || fail "no default agent in $lib"
    # The new agent works only with an app that has the inbox.
    curl -sf --max-time 10 --unix-socket /run/hagent/hagent.sock http://hagent/self |
        grep -q '"/inbox"' ||
        fail "the app does not list the route /inbox: update the app first"
    echo "These settings stay:"
    old_settings | tr -cd '[:print:]\n' | sed 's/^/  /'
    if [ -e "$link" ] || [ -L "$link" ]; then
        echo "/root/AGENTS.md exists and stays."
    else
        echo "/root/AGENTS.md becomes a link to /hagent/AGENTS.md."
    fi
}

# stdin: the root file system of the new image as a tar stream.
phase_stage() {
    rm -rf "$root/usr/local/lib/hagent-agent.new"
    mkdir -p "$stage"
    tar -x -C "$stage" ./usr/local/lib/hagent-agent ./etc/hagent-agent/instructions.md \
        ./etc/default/hagent-agent ./etc/systemd/system/hagent-agent.service
}

# Run the new agent code once, before the old agent stops.
phase_verify() {
    tree=$stage/usr/local/lib/hagent-agent
    cd /
    PYTHONPATH=$tree/src "$tree/venv/bin/python" -B -c '
import hagent_agent.__main__
from hagent_machine import Channel

Channel().facts()
' || fail "the new agent does not work in this machine; the old one still runs"
}

phase_apply() {
    before=$etc/before-image-$1
    mkdir -p "$before" "$(dirname "$settings")" "$(dirname "$unit")"
    merged_settings "$stage/etc/default/hagent-agent" > "$stage/settings.new"
    systemctl stop hagent-agent.service
    # After a failure, $previous holds the first agent: keep it.
    if [ -d "$previous" ]; then
        rm -rf "$root/usr/local/lib/hagent-agent"
    else
        mv "$lib" "$previous"
    fi
    mv "$stage/usr/local/lib/hagent-agent" "$lib"

    new=$stage/etc/hagent-agent/instructions.md
    keep "$etc/instructions.md" "$new" "$before"
    put "$new" "$etc/instructions.md"
    keep "$settings" "$stage/settings.new" "$before"
    put "$stage/settings.new" "$settings"
    new=$stage/etc/systemd/system/hagent-agent.service
    keep "$unit" "$new" "$before"
    put "$new" "$unit"
    if [ ! -e "$link" ] && [ ! -L "$link" ]; then
        ln -s /hagent/AGENTS.md "$link"
    fi
    systemctl daemon-reload
    systemctl start hagent-agent.service
}

# The agent must run for some seconds with no restart.
phase_running() {
    first=$(systemctl show -p MainPID --value hagent-agent.service)
    sleep "${HAGENT_UPDATE_WAIT:-8}"
    last=$(systemctl show -p MainPID --value hagent-agent.service)
    if [ "$first" = 0 ] || [ "$first" != "$last" ] ||
        ! systemctl is-active --quiet hagent-agent.service; then
        journalctl -u hagent-agent.service -n 20 --no-pager >&2 || true
        fail "hagent-agent.service does not run"
    fi
    echo "hagent-agent.service runs."
}

phase_finish() {
    sed "s/^IMAGE_VERSION=.*/IMAGE_VERSION=$1/" "$image" > "$stage/image"
    put "$stage/image" "$image"
    rm -rf "$root/usr/local/lib/hagent-agent.new" "$root/usr/local/lib/hagent-agent.old"
    echo "The old instructions, settings and unit are in /etc/hagent-agent/before-image-$1."
}

phase=$1
shift
case $phase in
    version | plan | stage | verify | apply | running | finish) "phase_$phase" "$@" ;;
    *) fail "no phase $phase" ;;
esac
