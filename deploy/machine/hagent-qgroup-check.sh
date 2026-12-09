#!/bin/sh
# The qgroup check of the machine pool (design-machine, decision D3).
#
# The btrfs quota of a machine does not hold while the qgroups of the pool
# are inconsistent (runtime spike, section 5). This script reads the
# qgroup state, runs a rescan when the state is inconsistent, and writes
# the result for the app: {"checked_at": <unix time>, "state": "..."}.
# The state is one of:
#   consistent     the qgroups hold;
#   rescanned      they were inconsistent, and the rescan worked;
#   rescan_failed  they were inconsistent, and the rescan failed;
#   quota_off      quotas are not enabled on the pool: no disk limit holds;
#   check_failed   "btrfs qgroup show" failed for another reason (for
#                  example a wrong POOL_PATH).
#
# The app container has no btrfs tools and no mount of the pool, so the
# host runs this script from hagent-qgroup-check.timer.
set -eu

POOL_PATH=${POOL_PATH:-/var/lib/incus/storage-pools/machines}
STATUS=${STATUS:-/var/lib/hagent-machines/qgroup-status.json}

# btrfs writes the warning "qgroup data inconsistent" to stderr. A failed
# show must not count as consistent.
if warning=$(btrfs qgroup show "$POOL_PATH" 2>&1 >/dev/null); then
    state=consistent
    case "$warning" in
    *inconsistent*)
        if btrfs quota rescan -w "$POOL_PATH"; then
            state=rescanned
        else
            state=rescan_failed
        fi
        ;;
    esac
else
    case "$warning" in
    *"not enabled"*) state=quota_off ;;
    *) state=check_failed ;;
    esac
    echo "btrfs qgroup show failed: $warning" >&2
fi

tmp="$STATUS.tmp"
printf '{"checked_at": %s, "state": "%s"}\n' "$(date +%s)" "$state" >"$tmp"
mv "$tmp" "$STATUS"
echo "qgroup state of $POOL_PATH: $state"
