#!/bin/sh
# The parts of a new release that are not in the repository /srv/agent: the packages, the
# service of the agent and its links. UPDATE.md has the whole way. As root, in the machine:
#
#   image/update.sh apply   after the merge. The agent goes on with the old program: this
#                           script never starts it again. A second run changes nothing.
#   image/update.sh back    the way back. It stops the agent, so start it with systemd-run.
set -eu
# The files that this script replaced, and the merge that brought them.
SAVED=/var/lib/agent-update
export UV_PYTHON=/usr/bin/python3 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
cd /srv/agent

packages() {
    uv sync --quiet --frozen --no-dev
}

apply() {
    if [ -n "$(git status --porcelain)" ]; then
        echo "commit or remove your open changes first (git status)" >&2
        exit 1
    fi
    # The newest merge of a release. A merge of other work can come after it.
    merge=
    for found in $(git rev-list --merges --first-parent HEAD); do
        case "$(git log -1 --format=%s "$found^2")" in
            "Start from "*) merge=$found; break ;;
        esac
    done
    [ -n "$merge" ] || { echo "there is no merge of a release" >&2; exit 1; }
    packages
    .venv/bin/python -c 'import agentd, agent_cli.__main__'
    # A second run for the same merge keeps the files of the first one.
    if [ "$(cat "$SAVED/merge" 2> /dev/null || true)" != "$merge" ]; then
        rm -rf /var/lib/agent-update
        mkdir -p "$SAVED/files"
        (cd image/rootfs && find . -type f) | while read -r file; do
            if [ -e "/$file" ]; then
                (cd / && cp -a --parents "$file" "$SAVED/files/")
            else
                echo "$file" >> "$SAVED/new"
            fi
        done
        [ -L /usr/local/bin/agent-cli ] ||
            echo usr/local/bin/agent-cli >> "$SAVED/new"
        echo "$merge" > "$SAVED/merge"
    fi
    cp -r image/rootfs/. /
    ln -sfn /srv/agent/.venv/bin/agent-cli /usr/local/bin/agent-cli
    systemctl daemon-reload
    command -v rg > /dev/null || echo "ripgrep is missing: see UPDATE.md"
    echo "Ready. As the last command of your turn:"
    echo "  systemd-run --on-active=20 --timer-property=AccuracySec=1s" \
        "systemctl restart agentd"
}

back() {
    merge=$(cat "$SAVED/merge")
    [ -z "$(git status --porcelain)" ] || { echo "commit your changes first" >&2; exit 1; }
    systemctl stop agentd
    # With an error, the agent of now starts again.
    trap 'git revert --abort 2> /dev/null || true; systemctl start agentd' EXIT
    # An agent from before the sessions needs its state in its own files.
    git cat-file -e "$merge^1:src/agent_cli/rollback.py" 2> /dev/null ||
        .venv/bin/python -m agent_cli.rollback
    git revert --no-edit --mainline 1 "$merge"
    packages
    cp -a "$SAVED/files/." /
    if [ -e "$SAVED/new" ]; then
        (cd / && while read -r file; do rm -f "$file"; done < "$SAVED/new")
    fi
    systemctl daemon-reload
}

case "${1:-}" in
    apply) apply ;;
    back) back ;;
    *) echo "use: image/update.sh apply | back" >&2; exit 2 ;;
esac
