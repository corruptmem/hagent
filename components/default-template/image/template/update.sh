#!/bin/sh
# Put a new release in place, or go back. UPDATE.md has the whole way. As root:
#
#   image/update.sh apply   after the merge, in the folder of the merge. It gets and checks
#                           all parts, saves what it replaces, and then swaps. It never
#                           starts the agent again. A second run changes nothing.
#   /var/lib/agent-update/update.sh back
#                           the way back, also after a stop in the middle. It stops the
#                           agent, so start it with systemd-run.
#
# In SAVED: `state` (the step, the older and the newer commit), `old/` and `new/` (the
# files outside the repository that it replaced, and their new versions), and `venv.old`
# or `venv.new`: the packages that are not in use.
#
# It works in new folders of `mktemp`, NEXT and WORK, and deletes no other folder.
set -eu
AGENT=/srv/agent
SAVED=/var/lib/agent-update
NEXT=
WORK=
export UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
MERGE=$(cd "$(dirname "$0")/.." && pwd -P)
cd /

fail() {
    echo "$1" >&2
    exit 1
}

clean() {
    [ -z "$(git -C "$1" status --porcelain)" ] || fail "commit the open changes in $1 first"
}

head_of() {
    git -C "$1" rev-parse HEAD
}

there() {
    [ -e "$1" ] || [ -L "$1" ]
}

same() {
    if [ -L "$1" ] || [ -L "$2" ]; then
        [ -L "$1" ] && [ -L "$2" ] && [ "$(readlink "$1")" = "$(readlink "$2")" ]
    else
        cmp -s "$1" "$2"
    fi
}

# Copy a file or a link in one step. It never follows a link at the target.
put() {
    mkdir -p "$(dirname "$2")"
    rm -f "$2.agent-update"
    cp -a "$1" "$2.agent-update"
    mv -fT "$2.agent-update" "$2"
}

state() {
    echo "$*" > "$SAVED/state.part"
    mv -f "$SAVED/state.part" "$SAVED/state"
}

# A second folder of the repository, at a commit.
second() {
    NEXT=$(mktemp -d /srv/agent-update.XXXXXX)
    git -C "$AGENT" worktree add --quiet --detach "$NEXT" "$1"
}

clear_own() {
    if [ -n "$NEXT" ]; then
        git -C "$AGENT" worktree remove --force "$NEXT" || rm -rf "$NEXT"
    fi
    [ -z "$WORK" ] || rm -rf "$WORK"
}

nothing() {
    trap - EXIT HUP INT TERM
    echo "stopped: nothing changed in $AGENT" >&2
    clear_own
    exit 1
}

# The packages of $NEXT in $NEXT/.venv, made for the folder $AGENT. The copy saves the
# download of what did not change.
packages() {
    cp -a "$AGENT/.venv" "$NEXT/.venv"
    (cd "$NEXT" && uv sync --quiet --frozen --no-dev)
    "$NEXT/.venv/bin/python" -c "import agentd
assert agentd.__file__.startswith('$NEXT/'), agentd.__file__"
    if [ -d "$NEXT/src/agent_cli" ]; then
        "$NEXT/.venv/bin/python" -c 'import agent_cli.__main__'
    fi
    grep -rlIF "$NEXT" "$NEXT/.venv" | while read -r file; do
        sed -i "s|$NEXT|$AGENT|g" "$file"
    done
}

# ------------------------------------------------------------------ the swap
# Both ways are complete and can run again after a stop at any point.

venv() {
    [ -d "$SAVED/venv.$1" ] || return 0
    [ ! -d "$AGENT/.venv" ] || mv -T "$AGENT/.venv" "$SAVED/venv.$2"
    mv -T "$SAVED/venv.$1" "$AGENT/.venv"
}

files() {
    (cd "$SAVED/new" && find . ! -type d | cut -c3-)
}

to_new() {
    git -C "$AGENT" reset --quiet --hard "$1"
    venv new old
    files | while read -r file; do
        # Not over a change since the look at this file.
        if ! there "/$file" || same "$SAVED/old/$file" "/$file"; then
            put "$SAVED/new/$file" "/$file"
        fi
    done
    systemctl daemon-reload
}

to_old() {
    git -C "$AGENT" reset --quiet --hard "$1"
    venv old new
    files | while read -r file; do
        if there "/$file" && ! same "$SAVED/new/$file" "/$file" &&
            ! same "$SAVED/old/$file" "/$file"; then
            put "/$file" "/$file.edited"
            echo "/$file changed after the update. This version is in /$file.edited"
        fi
        if there "$SAVED/old/$file"; then
            put "$SAVED/old/$file" "/$file"
        else
            rm -f "/$file"
        fi
    done
    systemctl daemon-reload
}

drop() {
    gone=$(mktemp -d "$SAVED.XXXXXX")
    mv "$SAVED" "$gone/"
    [ ! -e "$SAVED.before" ] || mv "$SAVED.before" "$SAVED"
    rm -rf "$gone"
}

# After a stop in the middle of a swap: go to the older program.
recover() {
    if [ ! -e "$SAVED" ] && [ -e "$SAVED.before" ]; then
        mv "$SAVED.before" "$SAVED"
    fi
    [ -e "$SAVED/state" ] || return 0
    read -r step old new < "$SAVED/state"
    [ "$step" != applied ] || return 0
    now=$(head_of "$AGENT")
    [ "$now" = "$old" ] || [ "$now" = "$new" ] ||
        fail "$AGENT has new commits after a stopped update. Go to $old or $new first"
    rm -f "$AGENT/.git/index.lock"
    if [ -n "$(git -C "$AGENT" status --porcelain)" ]; then
        git -C "$AGENT" diff --binary HEAD > "$SAVED.patch"
        echo "$AGENT had open changes. They are in $SAVED.patch"
    fi
    to_old "$old"
    drop
    echo "the older program is in place again"
}

# -------------------------------------------------------------------- apply

# The file is as in a release that the agent has, so nobody changed it here.
of_release() {
    [ -f "/$1" ] && [ ! -L "/$1" ] || return 1
    id=$(git -C "$NEXT" hash-object --no-filters "/$1") || return 1
    if grep -qxF "$id $1" "$NEXT/image/older-files"; then return 0; fi
    for release in $releases; do
        if [ "$(git -C "$NEXT" rev-parse -q --verify "$release:image/rootfs/$1")" = "$id" ]
        then return 0; fi
    done
    return 1
}

ready() {
    files | grep '\.new$' | while read -r file; do
        echo "/${file%.new} has your own changes and stays. Compare it with /$file"
    done
    command -v rg > /dev/null || echo "ripgrep is missing: see UPDATE.md"
    [ "$MERGE" = "$AGENT" ] ||
        echo "Your folder stays: git -C $AGENT worktree remove $MERGE"
    echo "Ready. As the last command of your turn:"
    echo "  systemd-run --on-active=20 --timer-property=AccuracySec=1s" \
        "systemctl restart agentd"
}

stopped() {
    trap - EXIT HUP INT TERM
    echo "the update failed: the older program comes back" >&2
    recover
    clear_own
    exit 1
}

apply() {
    for folder in "$SAVED" "$SAVED.before"; do
        [ ! -e "$folder" ] || [ -e "$folder/state" ] ||
            fail "$folder is not of this script: move it first"
    done
    recover
    clean "$MERGE"
    new=$(head_of "$MERGE")
    if [ -e "$SAVED/state" ]; then
        read -r step old last < "$SAVED/state"
        if [ "$MERGE" = "$AGENT" ] || [ "$new" = "$last" ]; then
            ready
            return
        fi
    fi
    trap nothing EXIT
    trap 'exit 1' HUP INT TERM
    clean "$AGENT"
    old=$(head_of "$AGENT")
    [ "$old" != "$new" ] || fail "$MERGE has no merge: see UPDATE.md"
    git -C "$MERGE" merge-base --is-ancestor "$old" "$new" ||
        fail "$AGENT has newer commits: git -C $MERGE merge $old"
    second "$new"
    packages

    WORK=$(mktemp -d "$SAVED.XXXXXX")
    work=$WORK
    mkdir -p "$work/old" "$work/new" "$work/all/usr/local/bin"
    cp -a "$NEXT/image/rootfs/." "$work/all/"
    ln -s "$AGENT/.venv/bin/agent-cli" "$work/all/usr/local/bin/agent-cli"
    releases=$(git -C "$NEXT" log --format=%H --extended-regexp \
        --grep='^Start from [^ ]+ [^ ]+$')
    (cd "$work/all" && find . ! -type d | cut -c3-) | while read -r file; do
        target=$file
        if there "/$file"; then
            if same "$work/all/$file" "/$file"; then continue; fi
            if ! of_release "$file"; then target=$file.new; fi
        fi
        if there "/$target"; then put "/$target" "$work/old/$target"; fi
        put "$work/all/$file" "$work/new/$target"
    done
    cp "$NEXT/image/update.sh" "$work/update.sh"
    mv -T "$NEXT/.venv" "$work/venv.new"
    echo "swap $old $new" > "$work/state"
    # The packages took some time.
    clean "$AGENT"
    [ "$(head_of "$AGENT")" = "$old" ] || fail "$AGENT has a new commit: start again"
    sync

    trap stopped EXIT
    rm -rf "$SAVED.before"
    [ ! -e "$SAVED" ] || mv -T "$SAVED" "$SAVED.before"
    mv -T "$work" "$SAVED"
    WORK=
    to_new "$new"
    "$AGENT/.venv/bin/python" -c "import agentd
assert agentd.__file__.startswith('$AGENT/'), agentd.__file__"
    state applied "$old" "$new"
    trap - EXIT HUP INT TERM
    rm -rf "$SAVED.before"
    clear_own
    ready
}

# --------------------------------------------------------------------- back

start() {
    trap - EXIT HUP INT TERM
    systemctl start agentd
    clear_own
}

forward() {
    trap - EXIT HUP INT TERM
    echo "the way back failed: the newer program goes on" >&2
    to_new "$head"
    state applied "$old" "$new"
    start
    exit 1
}

back() {
    [ -e "$SAVED/state" ] || [ -e "$SAVED.before" ] || fail "there is no update to take back"
    [ ! -e "$SAVED/state" ] || read -r step old new < "$SAVED/state"
    if [ "${step:-}" != applied ]; then
        systemctl stop agentd
        trap start EXIT
        recover
        return
    fi
    # Get and check all parts first.
    trap nothing EXIT
    trap 'exit 1' HUP INT TERM
    clean "$AGENT"
    head=$(head_of "$AGENT")
    second "$head"
    git -C "$NEXT" diff --binary --no-renames --no-ext-diff "$new" "$old" |
        git -C "$NEXT" apply --quiet --3way --index ||
        fail "your later commits changed the same lines. Revert them first"
    git -C "$NEXT" commit --quiet -m "Go back to the program from before the update" \
        -m "To take the update again: git revert this commit in a second folder."
    back=$(head_of "$NEXT")
    if [ ! -d "$SAVED/venv.old" ] ||
        ! git -C "$NEXT" diff --quiet "$old" "$back" -- pyproject.toml uv.lock; then
        packages
        rm -rf "$SAVED/venv.old"
        mv -T "$NEXT/.venv" "$SAVED/venv.old"
    fi

    trap start EXIT
    systemctl stop agentd
    clean "$AGENT"
    [ "$(head_of "$AGENT")" = "$head" ] || fail "$AGENT has a new commit: start again"
    # An agent from before the sessions needs its state in its own files.
    [ -e "$NEXT/src/agent_cli/rollback.py" ] ||
        "$AGENT/.venv/bin/python" -m agent_cli.rollback
    trap forward EXIT
    state back "$back" "$head"
    to_old "$back"
    trap start EXIT
    drop
}

case "${1:-}" in
    apply) apply ;;
    back) back ;;
    *) fail "use: image/update.sh apply | back" ;;
esac
exit
