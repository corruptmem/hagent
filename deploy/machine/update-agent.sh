#!/usr/bin/env bash
# Update the default agent of one machine that exists (TASK-210.19).
#
# Usage: update-agent.sh [--dry-run] [--project NAME] MACHINE ROOTFS
#
#   MACHINE   the Incus name of the machine, for example hagent-a1b2c3
#   ROOTFS    rootfs.tar.xz of the new image (the output of image/build.sh)
#
# A machine keeps the root disk of its create, so a new image does not
# change it. This script puts the default agent of a new image into the
# machine. The other files of the machine stay.
#
# Run it as root on the sandbox host, after the update of the app. Save a
# version of the machine first: a revert to it brings the old agent back.
# --dry-run makes each check and changes nothing.
#
# The script sets the version in /etc/hagent-image last. So after a failure,
# run it again. update-agent-inside.sh holds the part that runs in the
# machine. README.md, section 9, gives the steps around this script.
set -euo pipefail

fail() {
    echo "update-agent.sh: $*" >&2
    exit 1
}

usage() {
    echo "usage: update-agent.sh [--dry-run] [--project NAME] MACHINE ROOTFS" >&2
    exit 2
}

here=$(cd "$(dirname "$0")" && pwd)
inside=$(cat "$here/update-agent-inside.sh")
dry_run=
project=default
while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) dry_run=1 ;;
        --project)
            [ $# -ge 2 ] || usage
            project=$2
            shift
            ;;
        -*) usage ;;
        *) break ;;
    esac
    shift
done
[ $# -eq 2 ] || usage
machine=$1
rootfs=$2
[[ $machine =~ ^[A-Za-z][A-Za-z0-9-]*$ ]] || fail "not a machine name: $machine"
[[ $project =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || fail "not a project name: $project"
[ -r "$rootfs" ] || fail "cannot read $rootfs"
for tool in incus xz tar; do
    command -v "$tool" >/dev/null || fail "$tool is necessary"
done

# Run one phase of update-agent-inside.sh in the machine.
in_machine() {
    incus exec "$machine" --project "$project" -- sh -c "$inside" update-agent "$@"
}

incus exec "$machine" --project "$project" -- true </dev/null ||
    fail "the machine $machine does not run"

# A version is an Incus snapshot with the name <reason>-<UTC time>-<random>.
# The broken version of a revert is no state to go back to.
version=$(incus query "/1.0/instances/$machine/snapshots?project=$project" |
    grep -oE '(agent|schedule|definition)-[0-9]{8}t[0-9]{6}z-[a-z0-9]{6}' |
    sort -t- -k2 | tail -n 1) || true
[ -n "$version" ] ||
    fail "the machine $machine has no saved version: save one first"

# This also reads the whole file, so it finds a damaged copy.
new=$(xz -dc "$rootfs" | tar -xO ./etc/hagent-image | sed -n 's/^IMAGE_VERSION=//p') ||
    fail "$rootfs is not the rootfs.tar.xz of a machine image"
[[ $new =~ ^[0-9]+$ ]] || fail "$rootfs names no image version"
old=$(in_machine version </dev/null)
[[ $old =~ ^[0-9]+$ ]] || fail "the machine $machine names no image version"

echo "machine $machine: image version $old, new version $new"
echo "newest saved version: $version"
if [ "$old" -gt "$new" ]; then
    fail "the machine has a newer image version"
fi
if [ "$old" -eq "$new" ]; then
    echo "The default agent has this version already."
    # A dry run changes nothing, also not the files of the old layout.
    if [ -z "$dry_run" ]; then
        in_machine tidy </dev/null
    fi
    in_machine running </dev/null
    exit 0
fi

in_machine plan </dev/null
if [ -n "$dry_run" ]; then
    echo "Dry run: no change."
    exit 0
fi

echo "Copy the new agent into the machine."
xz -dc "$rootfs" | in_machine stage
in_machine verify </dev/null
echo "Replace the agent."
in_machine apply "$new" </dev/null ||
    fail "the update stopped: run it again, or revert to $version in the UI"
in_machine running </dev/null ||
    fail "the new agent does not run: run the update again, or revert to $version in the UI"
in_machine finish "$new" </dev/null
echo "Done. Now send a chat message to the agent as a check, and save a new version:"
echo "a revert to a version from before this update brings the old agent back."
