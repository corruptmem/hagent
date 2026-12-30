#!/bin/sh
# The quota check of the machine pool (design-machine, decision D3).
#
#   hagent-qgroup-check          one check, then exit
#   hagent-qgroup-check --watch  check all the time (the systemd service)
#
# One check does two things:
#
# 1. It turns on "quota_override" of the pool. Then a process with
#    CAP_SYS_RESOURCE of the host passes a disk limit. Incus has it, so Incus
#    can start a machine with a full disk. Root in a machine does not have it,
#    so the limit of the machine holds. The kernel forgets this switch at each
#    mount of the pool.
# 2. It makes the qgroups consistent. A disk limit does not hold while they are
#    inconsistent. The kernel can leave them so when it drops a removed
#    volume, for example after a revert. Only a rescan repairs them.
#
# It writes the result for the app:
#   {"checked_at": <unix time>, "state": "..."}
# The state is one of:
#   consistent     the qgroups hold;
#   rescanned      they were inconsistent, and the rescan worked;
#   rescan_failed  they were inconsistent, and the rescan failed;
#   quota_off      quotas are not enabled on the pool: no disk limit holds;
#   check_failed   "btrfs qgroup show" failed for another reason (for
#                  example a wrong POOL_PATH).
# The app knows one more state, "other_limit", for a host that holds the disk
# limits with no btrfs quota. This script never writes it.
#
# The app container has no btrfs tools, a read-only mount of the pool and no
# permission for a rescan or for the switch, so the host runs this script.
set -eu

POOL_PATH=${POOL_PATH:-/var/lib/incus/storage-pools/machines}
STATUS=${STATUS:-/var/lib/hagent-machines/qgroup-status.json}
SYSFS=${SYSFS:-/sys/fs/btrfs}
# The seconds between two reads of the flag, and between two full checks.
POLL=${POLL:-2}
FULL=${FULL:-3600}

# The sysfs directory of the pool. Empty when the pool is not mounted.
pool_sysfs() {
    uuid=$(findmnt -n -o UUID -M "$POOL_PATH" 2>/dev/null) || uuid=
    if [ -n "$uuid" ] && [ -d "$SYSFS/$uuid" ]; then
        echo "$SYSFS/$uuid"
    fi
}

# Print the content of a sysfs file, or nothing.
value() {
    v=
    if [ -r "$1" ]; then
        read -r v <"$1" || true
    fi
    echo "$v"
}

override() {
    if [ -n "$1" ] && [ "$(value "$1/quota_override")" = 0 ]; then
        if echo 1 >"$1/quota_override"; then
            echo "quota_override is on for $POOL_PATH"
        fi
    fi
}

# btrfs writes the warning "qgroup data inconsistent" to stderr. A failed
# show must not count as consistent.
read_state() {
    if warning=$(btrfs qgroup show "$POOL_PATH" 2>&1 >/dev/null); then
        case "$warning" in
        *inconsistent*) state=inconsistent ;;
        *) state=consistent ;;
        esac
    else
        case "$warning" in
        *"not enabled"*) state=quota_off ;;
        *) state=check_failed ;;
        esac
        echo "btrfs qgroup show failed: $warning" >&2
    fi
}

# A rescan that overlaps the drop of a volume can end in the inconsistent
# state again. So first wait for the open drops: the sync of the file system
# starts them. Then read the state again after the rescan.
repair() {
    for _ in 1 2 3; do
        btrfs filesystem sync "$POOL_PATH" >/dev/null || true
        timeout 60 btrfs subvolume sync "$POOL_PATH" >/dev/null || true
        btrfs quota rescan -w "$POOL_PATH" >/dev/null || true
        read_state
        case "$state" in
        consistent)
            state=rescanned
            echo "the qgroups of $POOL_PATH were inconsistent; the rescan worked"
            return
            ;;
        inconsistent) ;;
        *) return ;;
        esac
    done
    state=rescan_failed
    echo "the qgroups of $POOL_PATH are inconsistent after 3 rescans" >&2
}

check() {
    override "$(pool_sysfs)"
    read_state
    if [ "$state" = inconsistent ]; then
        repair
    fi
    tmp="$STATUS.tmp"
    printf '{"checked_at": %s, "state": "%s"}\n' "$(date +%s)" "$state" >"$tmp"
    mv "$tmp" "$STATUS"
}

if [ "${1:-}" != --watch ]; then
    check
    exit 0
fi

# Two reads of sysfs in each round: no btrfs command, no write. A rescan that
# failed runs again at the next full check, not in each round.
dir=$(pool_sysfs)
next=0
state=
while :; do
    if [ -z "$dir" ] || [ ! -d "$dir" ]; then
        dir=$(pool_sysfs)
        # The pool is there again: check it now.
        [ -z "$dir" ] || next=0
    fi
    override "$dir"
    if [ "$(date +%s)" -ge "$next" ]; then
        check || echo "the check failed" >&2
        next=$(($(date +%s) + FULL))
    elif [ "$state" != rescan_failed ] && [ -n "$dir" ] &&
        [ "$(value "$dir/qgroups/inconsistent")" = 1 ]; then
        check || echo "the check failed" >&2
    fi
    sleep "$POLL"
done
