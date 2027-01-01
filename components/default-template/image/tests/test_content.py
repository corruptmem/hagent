"""The content of machine.tar.xz, without a start of the machine.

python3 image/tests/test_content.py [tar file]
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

OUT = Path(__file__).parents[1] / "out" / "machine.tar.xz"
# Each file of /srv/agent, but the packages (.venv) and the repository (.git).
AGENT = {
    ".gitignore",
    "LICENSE",
    "image/UPDATE.md",
    "image/older-files",
    "image/update.sh",
    "image/rootfs/etc/profile.d/hagent.sh",
    "image/rootfs/etc/systemd/system/agentd.service",
    "image/rootfs/etc/systemd/system/service.d/10-hagent-env.conf",
    "image/rootfs/etc/tmux.conf",
    "pyproject.toml",
    "settings.env",
    "skills/own-code/SKILL.md",
    "skills/own-code/door.py",
    "skills/own-code/events.md",
    "skills/own-code/level.py",
    "skills/own-context/SKILL.md",
    "skills/shell-and-sub-agents/SKILL.md",
    "skills/shell-and-sub-agents/programs.md",
    "skills/shell-and-sub-agents/sub-agents.md",
    "skills/show-in-hagent/SKILL.md",
    "skills/systemd-services/SKILL.md",
    "skills/systemd-services/more.md",
    "skills/systemd-services/page.md",
    "uv.lock",
    "src/agent_cli/instructions.md",
    "src/agentd/__init__.py",
    "src/agentd/__main__.py",
    "src/agentd/processes.py",
    "src/agentd/root.py",
    *(
        f"src/agent_cli/{name}.py"
        for name in (
            "__init__",
            "__main__",
            "alive",
            "answer",
            "app",
            "args",
            "channel",
            "check",
            "controls",
            "context",
            "delivery",
            "edit",
            "files",
            "history",
            "journal",
            "metadata",
            "meter",
            "models",
            "options",
            "prompts",
            "record",
            "replies",
            "rollback",
            "rooms",
            "settings",
            "spending",
            "status",
            "store",
            "telemetry",
            "terminal",
            "tools",
            "trace",
            "turns",
            "waits",
            "workfile",
            "worker",
        )
    ),
}
DEVELOPMENT = ("pytest", "mypy", "ruff", "xdist")
OPEN = 0o755
# The only folders that a user other than root cannot enter.
PRIVATE = re.compile(
    r"root(/\.ssh)?|etc/(credstore(\.encrypted)?|ssl/private)"
    r"|var/(cache|lib|log)/private|var/cache/(ldconfig|apt/archives/partial)"
)
PROGRAMS = ("tmux", "git", "curl", "jq", "rg")
EMPTY = ("hagent/ipc", "hagent/bin", "hagent/run")
LINKS = {
    "usr/local/bin/hagent-cli": "/hagent/bin/hagent-cli",
    "usr/local/bin/agent-cli": "/srv/agent/.venv/bin/agent-cli",
    "root/AGENTS.md": "/hagent/run/AGENTS.md",
    "etc/systemd/system/systemd-modules-load.service": "/dev/null",
    "etc/systemd/system/tmp.mount": "/dev/null",
}
# Traces of Docker, of the build host and of the build.
GONE = (
    ".dockerenv",
    "usr/sbin/policy-rc.d",
    "etc/apt/apt.conf.d/docker-clean",
    "etc/dpkg/dpkg.cfg.d/docker-apt-speedup",
    "provenance.json",
)
SETUID = {
    "chage",
    "chfn",
    "chsh",
    "expiry",
    "gpasswd",
    "mount",
    "newgrp",
    "passwd",
    "su",
    "umount",
    "dbus-daemon-launch-helper",
    "unix_chkpwd",
}


def check(path: Path) -> list[str]:  # noqa: PLR0912 - one step for each rule
    problems: list[str] = []
    found: dict[str, tarfile.TarInfo] = {}
    texts: dict[str, str] = {}
    wanted = (
        "etc/hostname",
        "etc/hosts",
        "etc/resolv.conf",
        "etc/machine-id",
        "etc/hagent-image",
        "etc/hagent-manifest.json",
        "etc/apt/sources.list",
    )
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(path, "r|xz") as tar:
            for item in tar:
                name = item.name.removeprefix("./").strip("/")
                found[name] = item
                if item.isdev():
                    problems.append(f"device node: {name}")
                if name in wanted:
                    file = tar.extractfile(item)
                    texts[name] = file.read().decode() if file else ""
                if name.startswith("srv/agent/") and "/.venv" not in name:
                    tar.extract(item, folder, filter="data")
        agent = Path(folder) / "srv/agent"
        problems += repository(agent, texts.get("etc/hagent-image", ""))

    problems += manifest(texts.get("etc/hagent-manifest.json", ""), path)
    files = {
        name.removeprefix("srv/agent/")
        for name, item in found.items()
        if name.startswith("srv/agent/")
        and not item.isdir()
        and not re.search(r"/(\.venv|\.git|__pycache__)/", name)
    }
    problems += [f"not named, but in the image: {n}" for n in sorted(files - AGENT)]
    problems += [f"named, but not in the image: {n}" for n in sorted(AGENT - files)]
    problems += [
        f"development package: {n}"
        for n in found
        if re.search(rf"site-packages/_?({'|'.join(DEVELOPMENT)})(/|$)", n)
    ]
    top = found.get(".") or found.get("")
    if top is None or not top.isdir() or top.mode != OPEN or top.uid:
        problems.append("no entry for / with the mode 755 and the owner root")
    for name in EMPTY:
        if name not in found or not found[name].isdir():
            problems.append(f"no folder: {name}")
        if any(n.startswith(f"{name}/") for n in found):
            problems.append(f"not empty: {name}")
    for name, target in LINKS.items():
        if name not in found or found[name].linkname != target:
            problems.append(f"no link: {name} -> {target}")
    problems += [f"no program: {n}" for n in PROGRAMS if f"usr/bin/{n}" not in found]
    problems += [f"left from the build: {n}" for n in GONE if n in found]
    problems += [
        f"unknown setuid or setgid file: {n}"
        for n, item in found.items()
        if item.isfile() and item.mode & 0o6000 and Path(n).name not in SETUID
    ]
    problems += [
        f"writable for all: {n}"
        for n, item in found.items()
        if (item.isfile() or item.isdir())
        and item.mode & 0o002
        and not item.mode & 0o1000
    ]
    problems += [
        f"not owned by root: {n}"
        for n, item in found.items()
        if n.startswith(("srv/", "etc/", "usr/", "hagent")) and item.uid
    ]
    problems += [
        f"closed folder: {n}"
        for n, item in found.items()
        if item.isdir()
        and item.mode & 0o005 != 0o005
        and not PRIVATE.fullmatch(n)
        and not n.startswith("srv/agent/.git/")
    ]
    if texts.get("etc/hostname") != "machine\n":
        problems.append("wrong /etc/hostname")
    if texts.get("etc/resolv.conf") != "" or texts.get("etc/machine-id") != "":
        problems.append("/etc/resolv.conf or /etc/machine-id is not empty")
    if "snapshot" in texts.get("etc/apt/sources.list", "snapshot"):
        problems.append("apt uses the snapshot of the build")
    if not re.search(r"^IMAGE_VERSION=\d+$", texts.get("etc/hagent-image", ""), re.M):
        problems.append("no IMAGE_VERSION in /etc/hagent-image")
    return problems


def manifest(text: str, image: Path) -> list[str]:
    """The manifest: the same as beside the image, with each skill of the image."""
    beside = image.with_name(f"{image.name}.manifest.json")
    if not beside.is_file() or beside.read_text() != text:
        return ["the manifest beside the image is not the one in the image"]
    skills = {
        f"skills/{skill['name']}/SKILL.md" for skill in json.loads(text)["skills"]
    }
    if skills != {name for name in AGENT if name.endswith("/SKILL.md")}:
        return ["the manifest does not name the skills of the image"]
    return []


def repository(agent: Path, metadata: str) -> list[str]:
    """The repository of the machine: one commit, with nothing left over."""

    def git(*args: str) -> str:
        command = ["git", "-c", f"safe.directory={agent}", "-C", str(agent), *args]
        done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
        return done.stdout.strip()

    problems = []
    if git("rev-list", "--all", "--count") != "1":
        problems.append("the repository of the machine has more than one commit")
    if changed := git("status", "--porcelain"):
        problems.append(f"the repository of the machine is not clean: {changed}")
    if set(git("ls-files").splitlines()) != AGENT:
        problems.append("the commit of the machine does not hold the named files")
    source = "hagent/components/default-template"
    fields = dict(line.split("=", 1) for line in metadata.splitlines() if "=" in line)
    commit = fields.get("COMMIT", "")
    version = fields.get("RELEASE", "")
    if fields.get("SOURCE") != source or not re.fullmatch(
        "[0-9a-f]{40}(-dirty)?", commit
    ):
        problems.append("wrong source or commit in /etc/hagent-image")
    if not re.fullmatch(r"(default-template-v.+|[0-9a-f]{7,40}(-dirty)?)", version):
        problems.append("wrong release in /etc/hagent-image")
    expected = f"Start from {source} {version}\n\nSource-Commit: {commit}"
    if git("log", "-1", "--format=%B") != expected:
        problems.append("the first commit does not match /etc/hagent-image")
    print(git("log", "-1", "--format=%an, %aI%n%B"))
    return problems


if __name__ == "__main__":
    faults = check(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT)
    for fault in faults[:60]:
        print("FAIL", fault)
    print("content:", f"{len(faults)} faults" if faults else "ok")
    sys.exit(bool(faults))
