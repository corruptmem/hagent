"""The part of the playground in Incus, on the computer itself. Incus runs the machines
of the agents, as on a real installation (deploy/machine/README.md).

Each playground has a project of its own in Incus, with the name of the playground. A
project is a part of Incus with its own machines and images. The app gets a certificate
that Incus accepts only for this project (``incus_gate.py``). The stop deletes all of
it.

Two things stay, as the images of Docker do: the storage pool of the machines and the
newest images in it (the project ``IMAGES``). So a start with the same image is fast.
``clean`` deletes them.

It calls the programs ``incus`` and ``openssl``, and needs only the standard library.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import ipaddress
import json
import shutil
import socket
import ssl
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The pool and the images of all playgrounds of this computer.
POOL = "hagent-playground-machines"
POOL_DIR = f"/var/lib/incus/storage-pools/{POOL}"
# The pool is one file. It grows with its content, up to this size.
POOL_SIZE = "100GiB"
IMAGES = "hagent-playground-images"
KEPT_IMAGES = 3
# The mark of what the playground made. It uses and deletes no project and no pool
# without it.
MARK = "user.hagent.playground"
# The fingerprints of the certificates and the images that a playground made, in the
# settings of its project. It deletes no other one.
CERTIFICATES = "user.hagent.certificates"
IMPORTED = "user.hagent.images"
# The first host user ID of the machines. Two playgrounds at the same time need other
# ranges, and a real installation has the ones below (``machine.idmap_base_first``).
IDMAP = "user.hagent.idmap_base"
IDMAP_FIRST = 600_000_000
IDMAP_SLOTS = 64
IDMAP_STEP = IDMAP_SLOTS * 65536
IDMAP_PARTS = 90
LOCK_SECONDS = 120
CLEAN_SECONDS = 60
INSTALL = """\
the machines of the agents need Incus 6.0 or later with btrfs. On Debian or Ubuntu:
  sudo apt install incus btrfs-progs openssl
  sudo incus admin init --minimal
Then set HAGENT_PLAYGROUND_SUDO=1, or join the group incus-admin and sign in again"""

type Json = dict[str, Any]


class IncusError(Exception):
    """A problem with Incus that the person can solve."""


@dataclass(frozen=True)
class Machines:
    """The project ``project`` in Incus."""

    project: str
    sudo: bool = False

    def run(self, *args: str, project: str | None = None, data: bytes = b"") -> str:
        """The output of ``incus``. It reads only ``data`` and never the terminal:
        ``incus project create`` waits for a text there."""
        command = ["sudo"] if self.sudo else []
        command += ["incus", *args]
        if project:
            command.insert(-len(args), f"--project={project}")
        done = subprocess.run(  # noqa: S603 - fixed commands
            command, check=False, capture_output=True, input=data
        )
        if done.returncode:
            error = done.stderr.decode(errors="replace").strip()
            hint = f"\n{INSTALL}" if "needed permissions" in error else ""
            msg = f"incus {' '.join(args[:2])}: {error}{hint}"
            raise IncusError(msg)
        return done.stdout.decode(errors="replace")

    def read(self, *args: str, project: str | None = None) -> Any:
        return json.loads(self.run(*args, "--format=json", project=project))

    def check(self) -> None:
        for program in ("incus", "openssl"):
            if shutil.which(program) is None:
                msg = f"{program} is missing: {INSTALL}"
                raise IncusError(msg)
        self.run("project", "list")

    def projects(self) -> dict[str, Json]:
        """The projects of the playgrounds, and their settings."""
        found = self.read("project", "list")
        return {p["name"]: p["config"] for p in found if p["config"].get(MARK)}

    # ---------------------------------------------------------------- start

    def start(self, root: str) -> tuple[str, int]:
        """Make the project. The one of the service is there already, with its machines.
        ``root`` is the machine folder of the app on this computer. The result is the
        certificate with its key, and the first host user ID."""
        with lock():
            self._shared()
            projects = self.projects()
            if self.project in projects:
                return self._certificate(), int(projects[self.project][IDMAP])
            taken = {c.get(IDMAP) for c in projects.values()}
            first = next(
                base
                for n in range(IDMAP_PARTS)
                if str(base := IDMAP_FIRST + n * IDMAP_STEP) not in taken
            )
            # The app sets its own filter of system calls, a fixed range of user IDs and
            # nesting. The first two are "low-level" for Incus.
            config = {
                MARK: "true",
                IDMAP: str(first),
                "features.images": "true",
                "features.profiles": "true",
                "restricted": "true",
                "restricted.containers.lowlevel": "allow",
                "restricted.containers.nesting": "allow",
                "restricted.devices.disk": "allow",
                "restricted.devices.disk.paths": f"{root},{POOL_DIR}",
                "restricted.devices.nic": "block",
                "restricted.devices.proxy": "allow",
                "restricted.snapshots": "allow",
            }
            options = [f"--config={key}={value}" for key, value in config.items()]
            self.run("project", "create", self.project, *options)
        return self._certificate(), first

    def _pool(self) -> bool:
        """True: the pool is there, and a playground made it. Another pool with this
        name stays as it is."""
        for pool in self.read("storage", "list"):
            if pool["name"] == POOL:
                if pool["driver"] == "btrfs" and pool["config"].get(MARK):
                    return True
                msg = (
                    f"the storage pool {POOL} has no mark of the playground. Look at"
                    " what is in it. Only when a playground made it, mark it:"
                    f" incus storage set {POOL} {MARK}=true"
                )
                raise IncusError(msg)
        return False

    def _shared(self) -> None:
        if not self._pool():
            options = (f"size={POOL_SIZE}", f"{MARK}=true")
            self.run("storage", "create", POOL, "btrfs", *options)
        if IMAGES not in self.projects():
            self.run("project", "create", IMAGES, f"--config={MARK}=images")

    def _certificate(self) -> str:
        with tempfile.TemporaryDirectory() as folder:
            key, certificate = Path(folder, "key"), Path(folder, "certificate")
            command = (
                *("openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-batch"),
                *("-pkeyopt", "ec_paramgen_curve:P-384", "-days", "3650"),
                *("-subj", f"/CN={self.project}"),
                *("-keyout", str(key), "-out", str(certificate)),
            )
            subprocess.run(command, check=True, capture_output=True)  # noqa: S603
            der = ssl.PEM_cert_to_DER_cert(certificate.read_text())
            self._record(CERTIFICATES, hashlib.sha256(der).hexdigest())
            options = (f"--name={self.project}", f"--projects={self.project}")
            self.run(
                *("config", "trust", "add-certificate", str(certificate)),
                *("--restricted", *options),
            )
            return certificate.read_text() + key.read_text()

    def _recorded(self, kind: str) -> list[str]:
        """The fingerprints of what this playground made. None for a foreign project."""
        return str(self.projects().get(self.project, {}).get(kind, "")).split()

    def _record(self, kind: str, *new: str) -> None:
        """Add them to the record, before Incus has them: so none is forgotten."""
        found = " ".join(dict.fromkeys([*self._recorded(kind), *new]))
        self.run("project", "set", self.project, f"{kind}={found}")

    def give_image(self, folder: Path) -> str:
        """Put the machine image in ``folder`` into the project. The app finds it there
        and imports nothing. Incus unpacks an image only once, for the project
        ``IMAGES``, and each machine is a copy on write of the result. The result is the
        fingerprint."""
        files = (str(folder / "metadata.tar"), str(folder / "machine.tar.xz"))
        fingerprint = (folder / "fingerprint").read_text()
        with lock():
            if fingerprint not in self._images(IMAGES):
                self.run("image", "import", *files, project=IMAGES)
            name = f"unpack-{fingerprint[:12]}"
            if fingerprint not in self._unpacked():
                with contextlib.suppress(IncusError):
                    self.run("delete", "--force", name, project=IMAGES)
                # The size also turns on the disk limits of the pool.
                options = (f"--storage={POOL}", "--device=root,size=10GiB")
                self.run(
                    "init", fingerprint, name, "--no-profiles", *options, project=IMAGES
                )
                self.run("delete", "--force", name, project=IMAGES)
            for old in self._images(IMAGES)[KEPT_IMAGES:]:
                if old != fingerprint:
                    self.run("image", "delete", old, project=IMAGES)
        if fingerprint not in self._images(self.project):
            self._record(IMPORTED, fingerprint)
            self.run("image", "import", *files, project=self.project)
        return fingerprint

    def trim(self, current: str) -> None:
        """Delete the images of the versions before from the project. The app deletes
        only the ones that it imported itself. An image stays while a machine has it."""
        machines = self.read("list", project=self.project)
        used = {m["config"].get("volatile.base_image") for m in machines} | {current}
        there = {*self._images(self.project)}
        kept = []
        for image in self._recorded(IMPORTED):
            if image in used:
                kept.append(image)
            elif image in there:
                self.run("image", "delete", image, project=self.project)
        self.run("project", "set", self.project, f"{IMPORTED}={' '.join(kept)}")

    def _images(self, project: str) -> list[str]:
        """The fingerprints, the newest first."""
        found = self.read("image", "list", project=project)
        found.sort(key=lambda image: image["uploaded_at"], reverse=True)
        return [image["fingerprint"] for image in found]

    def _unpacked(self) -> set[str]:
        """The images that Incus unpacked in the pool."""
        volumes = self.read("storage", "volume", "list", POOL)
        return {v["name"] for v in volumes if v["type"] == "image"}

    # ------------------------------------------------------------------ use

    def inside(self, agent: str, *command: str) -> str:
        """The output of a command in the machine of an agent."""
        name = f"hagent-{agent.lower().replace('_', '-')}"
        return self.run("exec", name, "--", *command, project=self.project)

    def copy_source(self, folder: Path) -> None:
        """Copy the program files of the agent from ``folder`` to each machine that
        runs, and start the agent there again. Only ``.py`` and ``.md`` files: no
        machine gets another file of the person, for example a ``.env``."""
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w") as tar:
            for path in sorted((folder / "src").rglob("*")):
                good = path.suffix in {".py", ".md"} and not path.name.startswith(".")
                if good and path.is_file() and not path.is_symlink():
                    tar.add(path, path.relative_to(folder))
        unpack = ("tar", "--extract", "--no-same-owner", "--directory=/srv/agent")
        for item in self.read("list", project=self.project):
            if item["status"] == "Running":
                run = ("exec", item["name"], "--")
                self.run(*run, *unpack, project=self.project, data=packed.getvalue())
                restart = ("systemctl", "restart", "agentd")
                self.run(*run, *restart, project=self.project)
                print(f"copied the agent to {item['name']}")

    # ----------------------------------------------------------------- stop

    def names(self) -> list[str]:
        return [item["name"] for item in self.read("list", project=self.project)]

    def lock_out(self) -> None:
        """Delete the certificates that this playground made for its app."""
        if made := self._recorded(CERTIFICATES):
            trusted = self.read("config", "trust", "list")
            for item in trusted:
                if item["fingerprint"] in made:
                    self.run("config", "trust", "remove", item["fingerprint"])
            self.run("project", "unset", self.project, CERTIFICATES)

    def stop(self) -> None:
        """Delete the project with all that is in it, and its certificate. It also
        works after a start that something killed."""
        if shutil.which("incus") is None:
            msg = f"incus is missing, so machines of {self.project} can still be there"
            raise IncusError(msg)
        self.lock_out()
        end = time.monotonic() + CLEAN_SECONDS
        while self.project in self.projects():
            try:
                if names := self.names():
                    self.run("delete", "--force", *names, project=self.project)
                for image in self._images(self.project):
                    self.run("image", "delete", image, project=self.project)
                self.run("project", "delete", self.project)
            except IncusError:
                # Incus can still do the last order of the app.
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)

    def clean(self) -> None:
        """Delete the pool and the images of all playgrounds, when none is there."""
        with lock():
            pool = self._pool()
            projects = self.projects()
            if others := projects.keys() - {IMAGES}:
                msg = f"a playground uses them: {', '.join(sorted(others))}"
                raise IncusError(msg)
            if IMAGES in projects:
                for image in self._images(IMAGES):
                    self.run("image", "delete", image, project=IMAGES)
                self.run("project", "delete", IMAGES)
            if pool:
                self.run("storage", "delete", POOL)


@contextlib.contextmanager
def lock() -> Iterator[None]:
    """One program at a time changes what the playgrounds share. It is an abstract
    socket, as in ``play.reserved_ports``: the kernel removes it with the program."""
    end = time.monotonic() + LOCK_SECONDS
    with socket.socket(socket.AF_UNIX) as held:
        while True:
            try:
                held.bind("\0hagent-playground-incus")
                break
            except OSError:
                if time.monotonic() > end:
                    msg = "another playground holds the lock of Incus"
                    raise IncusError(msg) from None
                time.sleep(0.2)
        yield


def own_networks(addresses: Sequence[Json]) -> list[str]:
    """The IPv4 networks of this computer, from ``ip -json address``. The filter of the
    app refuses them (filter.sh). It refuses each IPv6 address."""
    found = {
        ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network
        for link in addresses
        for a in link.get("addr_info", [])
        if a["family"] == "inet"
    }
    return [str(network) for network in sorted(found)]
