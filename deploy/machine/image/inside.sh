#!/bin/sh
# The build in the builder container (build.sh starts it). /build is this
# folder (read-only), /out the output folder.
set -eu

# The snapshot time, for example 20261208T000000Z, as seconds.
stamp=$(echo "$SNAPSHOT" | sed 's/^\(....\)\(..\)\(..\)T\(..\)\(..\)\(..\)Z$/\1-\2-\3 \4:\5:\6/')
SOURCE_DATE_EPOCH=$(date -u -d "$stamp" +%s)
export SOURCE_DATE_EPOCH
archive=http://snapshot.debian.org/archive

# The builder gets its tools from the same snapshot.
rm -f /etc/apt/sources.list.d/debian.sources
cat > /etc/apt/sources.list <<SOURCES
deb $archive/debian/$SNAPSHOT $SUITE main
deb $archive/debian-security/$SNAPSHOT $SUITE-security main
SOURCES
apt-get -qq -o Acquire::Check-Valid-Until=false update
apt-get -qq install -y --no-install-recommends mmdebstrap xz-utils >/dev/null

# Packages on top of minbase (Essential and Priority required).
packages=systemd-sysv,dbus,ca-certificates,curl,git,python3,python3-venv,procps,iproute2,less,jq,tzdata

mmdebstrap --quiet --variant=minbase --mode=root --format=tar \
    --aptopt='Acquire::Check-Valid-Until "false"' \
    --include="$packages" \
    --skip=output/dev \
    --customize-hook='/build/customize.sh "$1"' \
    "$SUITE" /out/rootfs.tar \
    "deb $archive/debian/$SNAPSHOT $SUITE main" \
    "deb $archive/debian/$SNAPSHOT $SUITE-updates main" \
    "deb $archive/debian-security/$SNAPSHOT $SUITE-security main"

xz -T1 -6 -c /out/rootfs.tar > /out/rootfs.tar.xz
rm -f /out/rootfs.tar

# The Incus metadata: a fixed creation date, the hostname and hosts
# templates.
meta=/tmp/meta
mkdir -p "$meta/templates"
cp /build/templates/hostname.tpl /build/templates/hosts.tpl "$meta/templates/"
cat > "$meta/metadata.yaml" <<META
architecture: x86_64
creation_date: $SOURCE_DATE_EPOCH
properties:
  os: debian
  release: $SUITE
  architecture: amd64
  variant: $IMAGE_ALIAS
  serial: "$IMAGE_VERSION-$SNAPSHOT"
  hagent.image_version: "$IMAGE_VERSION"
  description: hagent default machine image $IMAGE_VERSION (Debian $SUITE, snapshot $SNAPSHOT)
templates:
  /etc/hostname:
    when: [create, copy]
    template: hostname.tpl
  /etc/hosts:
    when: [create, copy]
    template: hosts.tpl
META
tar -C "$meta" --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 \
    --numeric-owner -cf - metadata.yaml templates | xz -T1 -6 -c > /out/meta.tar.xz

# Incus computes the fingerprint of a split image from both files.
cat /out/meta.tar.xz /out/rootfs.tar.xz | sha256sum | cut -d' ' -f1 > /out/fingerprint
