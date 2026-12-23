#!/bin/sh
# Prepare the machine for the agent. hagent runs this script as root at the
# first start of the machine, and again at each start until it succeeds. Run it
# by hand after a change of uv.lock. A second run is safe.
#
# It needs git, python3 (3.13) and uv of the machine image, and the hosts
# pypi.org and files.pythonhosted.org.
set -eu
cd "$(dirname "$0")"

# 1. The packages. uv checks the hash of each package against uv.lock. It
# takes only wheels, so no package runs a build script. It uses the Python of
# Debian and never downloads one.
export UV_CACHE_DIR="${UV_CACHE_DIR:-/var/cache/uv}"
export UV_PYTHON_DOWNLOADS=never
#
# A stop during the installation leaves packages with missing files, and uv
# does not see that. The mark says that the last installation came to its end.
# Without it, uv installs each package again.
mark=.venv/setup-complete
again=
[ -e "$mark" ] || again=--reinstall
rm -f "$mark"
uv sync --frozen --no-dev --no-build --python /usr/bin/python3 $again

# 2. The folder src/ on the path of the venv. So each program that runs with
# .venv/bin/python can import hagent_machine.
for site in .venv/lib/python3.*/site-packages; do
    echo "$PWD/src" > "$site/hagent-agent.pth"
done
.venv/bin/python -c 'import hagent_agent.__main__, hagent_machine'
touch "$mark"

# 3. The git history. hagent delivers the files with no history. The first
# commit names the commit of the template: an update from upstream needs it.
if ! git rev-parse --quiet --verify HEAD > /dev/null 2>&1; then
    git init --quiet --initial-branch=main .
    # A stop during an earlier "git add" can leave this file.
    rm -f .git/index.lock
    git config user.name "hagent agent"
    git config user.email "agent@hagent.invalid"
    git add --all
    base=$(sed -n "s/^HAGENT_TEMPLATE_COMMIT='\(.*\)'$/\1/p" \
        "${HAGENT_TEMPLATE_ENV:-/var/lib/hagent-template/template.env}" \
        2> /dev/null || true)
    if [ -n "$base" ]; then
        git commit --quiet -m "Start from the template" -m "Template-Commit: $base"
    else
        git commit --quiet -m "Start from the template"
    fi
fi
echo "setup: the agent is ready"
