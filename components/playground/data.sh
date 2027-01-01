#!/bin/sh
# The data of the service before an update: the databases of the app and of Home
# Assistant, and the token. play.py runs it while the service is stopped.
#
#   data.sh save      copy the data
#   data.sh restore   put the copy back
#   data.sh forget    delete the copy
#
# The file `whole` comes last and goes first. So a copy that something stopped never
# counts. A restore leaves the copy as it is, so it can run again. service.py knows which
# step an interruption stopped.
set -eu
empty() { find "$1" -mindepth 1 -delete; }

case "$1" in
save)
    rm -f /before/whole
    sync
    empty /before
    cp -a /now/. /before/
    sync
    touch /before/whole
    sync
    ;;
restore)
    [ -e /before/whole ] || { echo "there is no whole copy of the data" >&2; exit 1; }
    for part in data ha secrets; do
        empty "/now/$part"
        cp -a "/before/$part/." "/now/$part/"
    done
    sync
    ;;
forget)
    rm -f /before/whole
    empty /before
    ;;
esac
