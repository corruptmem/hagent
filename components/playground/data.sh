#!/bin/sh
# The data of the service before an update: the databases of the app and of Home
# Assistant, and the token. play.py runs it while the service is stopped.
#
#   data.sh save      copy the data
#   data.sh restore   put the copy back
#   data.sh forget    delete the copy
#
# The file `whole` comes last. So a copy that something stopped never counts. The file
# `restoring` is there while the data are not whole. Then the copy is the good one, and
# the next update ends this work first.
set -eu
empty() { find "$1" -mindepth 1 -delete; }
restore() {
    [ -e /before/whole ] || { echo "there is no whole copy of the data" >&2; exit 1; }
    touch /before/restoring
    for part in data ha secrets; do
        empty "/now/$part"
        cp -a "/before/$part/." "/now/$part/"
    done
    sync
    rm /before/restoring
}

case "$1" in
save)
    [ ! -e /before/restoring ] || restore
    empty /before
    cp -a /now/. /before/
    sync
    touch /before/whole
    ;;
restore)
    restore
    ;;
forget)
    empty /before
    ;;
esac
