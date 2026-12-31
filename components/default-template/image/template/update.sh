#!/bin/sh
# Put a new release in place, or go back. UPDATE.md has the whole way. As root:
#
#   image/update.sh apply   after the merge in /srv/agent-next. It gets and checks all parts
#                           there, saves what it replaces, and then swaps. It never starts
#                           the agent again. A second run changes nothing.
#   /var/lib/agent-update/update.sh back
#                           the way back, also after a stop in the middle. It stops the
#                           agent, so start it with systemd-run.
#
# In SAVED: `state` (the step, the older and the newer commit), `old/` and `new/` (the
# files outside the repository that it replaced, and their new versions), and `venv.old`
# or `venv.new`: the packages that are not in use.
set -eu
AGENT=/srv/agent
NEXT=/srv/agent-next
SAVED=/var/lib/agent-update
export UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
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

# The packages of $NEXT in $NEXT/.venv, made for the folder $AGENT. The copy saves the
# download of what did not change.
packages() {
    rm -rf "$NEXT/.venv"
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
    rm -rf "$SAVED.next"
    mv "$SAVED" "$SAVED.next"
    [ ! -e "$SAVED.before" ] || mv "$SAVED.before" "$SAVED"
    rm -rf "$SAVED.next"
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
    echo "Ready. As the last command of your turn:"
    echo "  systemd-run --on-active=20 --timer-property=AccuracySec=1s" \
        "systemctl restart agentd"
}

stopped() {
    trap - EXIT HUP INT TERM
    echo "the update failed: the older program comes back" >&2
    recover
    exit 1
}

apply() {
    recover
    if [ -e "$SAVED/state" ] && [ ! -d "$NEXT" ]; then
        ready
        return
    fi
    [ -d "$NEXT" ] || fail "there is no $NEXT: see UPDATE.md"
    trap 'echo "stopped: nothing changed in $AGENT" >&2' EXIT
    clean "$NEXT"
    clean "$AGENT"
    old=$(head_of "$AGENT")
    new=$(head_of "$NEXT")
    [ "$old" != "$new" ] ||
        fail "$NEXT has nothing new: git -C $AGENT worktree remove $NEXT"
    git -C "$NEXT" merge-base --is-ancestor "$old" "$new" ||
        fail "$AGENT has newer commits: git -C $NEXT merge $old"
    packages

    work=$SAVED.next
    rm -rf "$work"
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
    trap 'exit 1' HUP INT TERM
    rm -rf "$SAVED.before"
    [ ! -e "$SAVED" ] || mv "$SAVED" "$SAVED.before"
    mv "$work" "$SAVED"
    to_new "$new"
    "$AGENT/.venv/bin/python" -c "import agentd
assert agentd.__file__.startswith('$AGENT/'), agentd.__file__"
    state applied "$old" "$new"
    trap - EXIT HUP INT TERM
    rm -rf "$SAVED.before"
    git -C "$AGENT" worktree remove --force "$NEXT"
    ready
}

# --------------------------------------------------------------------- back

start() {
    trap - EXIT HUP INT TERM
    systemctl start agentd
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
    # Get and check all parts first, in a folder of this step only.
    NEXT=/srv/agent-back
    trap 'echo "stopped: nothing changed in $AGENT" >&2' EXIT
    clean "$AGENT"
    head=$(head_of "$AGENT")
    rm -rf /srv/agent-back
    git -C "$AGENT" worktree prune
    git -C "$AGENT" worktree add --quiet --detach "$NEXT"
    git -C "$NEXT" diff --binary --no-renames --no-ext-diff "$new" "$old" |
        git -C "$NEXT" apply --quiet --3way --index ||
        fail "your later commits changed the same lines. Revert them first"
    git -C "$NEXT" commit --quiet -m "Go back to the program from before the update" \
        -m "To take the update again: git revert this commit in /srv/agent-next."
    back=$(head_of "$NEXT")
    if [ ! -d "$SAVED/venv.old" ] ||
        ! git -C "$NEXT" diff --quiet "$old" "$back" -- pyproject.toml uv.lock; then
        packages
        rm -rf "$SAVED/venv.old"
        mv -T "$NEXT/.venv" "$SAVED/venv.old"
    fi

    trap start EXIT
    trap 'exit 1' HUP INT TERM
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
    git -C "$AGENT" worktree remove --force "$NEXT"
}

case "${1:-}" in
    apply) apply ;;
    back) back ;;
    *) fail "use: image/update.sh apply | back" ;;
esac
exit
