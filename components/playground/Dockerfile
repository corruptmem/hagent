# The two images that only the playground has. compose.yaml names the image of the
# machines (`machine`) and the one of the app (`app`).
#
# `tools`: a few programs of the system, for the filter (filter.sh) and for the quota
#          service of the machines (deploy/machine/hagent-qgroup-check.sh).
# `image`: the files of the machine image, as a release publishes them. Docker keeps each
#          step in its build cache, so a start with no change of the machine image does
#          not pack it again.

FROM debian:trixie@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c AS tools
RUN apt-get -qq update && \
    apt-get -qq install -y --no-install-recommends btrfs-progs iproute2 nftables xz-utils && \
    rm -rf /var/lib/apt/lists/*

FROM machine AS template
RUN git --git-dir=/srv/agent/.git bundle create --quiet /template.bundle main

# The same files as image/build.sh of the agent makes. The image never leaves this
# computer, so the fast level of xz is enough.
FROM tools AS pack
COPY --from=template /template.bundle /image/machine.tar.xz.template.bundle
RUN --mount=type=bind,from=machine,source=/,target=/machine \
    cd /image && \
    tar --create --directory=/machine --sort=name --numeric-owner . | \
        xz -T0 -0 > machine.tar.xz && \
    cp /machine/etc/hagent-manifest.json machine.tar.xz.manifest.json && \
    sha256sum machine.tar.xz > machine.tar.xz.sha256

# The metadata are the ones that the app makes. So Incus has the image already when the
# app wants to import it (play.py).
FROM app AS image
COPY --from=pack /image /image
RUN ["python", "-c", "import hashlib, pathlib\n\
from hagent_app.machine.images import metadata_tar\n\
image = pathlib.Path('/image')\n\
data = metadata_tar((image / 'machine.tar.xz.sha256').read_text().split()[0])\n\
(image / 'metadata.tar').write_bytes(data)\n\
whole = hashlib.sha256(data + (image / 'machine.tar.xz').read_bytes())\n\
(image / 'fingerprint').write_text(whole.hexdigest())\n"]
