"""Turn fetched data into a skill: a ``SKILL.md`` file, an archive or a tree.

A URL import gets one of these:

- a ``SKILL.md`` text;
- a zip archive or a gzip-compressed tar archive of a skill folder.

A Git import gets the files below one folder of one commit.

Archive limits (design section 13.7):

- at most ``MAX_ARCHIVE_MEMBERS`` members;
- at most ``MAX_ARCHIVE_BYTES`` of uncompressed data in total. A tar.gz
  archive is decompressed with this hard limit before the tar reader
  sees it;
- an extended tar header (long name, pax) of at most
  ``MAX_TAR_HEADER_BYTES``;
- a regular file only: the import skips folders, links and devices;
- a relative path with no ``..`` part;
- a file larger than the file limit of the skill format, or a file that is
  not UTF-8 text, is skipped and reported.
"""

from __future__ import annotations

import io
import posixpath
import tarfile
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass

from hagent_app.skills.format import (
    MAX_FILE_BYTES,
    SKILL_FILE,
    SkillDoc,
    SkillFormatError,
    check_path,
    parse_skill,
)

MAX_ARCHIVE_MEMBERS = 500
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
# The largest extended header (GNU long name or link, pax header).
MAX_TAR_HEADER_BYTES = 64 * 1024
_BLOCK = 512
_LONG_HEADERS = frozenset(b"LKxgX")
_ZIP_ERRORS = (
    RuntimeError,
    NotImplementedError,
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    OSError,
    ValueError,
)


@dataclass(frozen=True, slots=True)
class ImportedSkill:
    """A parsed skill and the files that the import skipped."""

    doc: SkillDoc
    skipped: tuple[str, ...] = ()


def _safe_member(name: str) -> str | None:
    """The normalised relative path, or ``None`` for an unsafe path."""
    name = name.replace("\\", "/")
    if name.startswith("/") or not name:
        return None
    parts = [p for p in name.split("/") if p not in {"", "."}]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def _too_many() -> SkillFormatError:
    return SkillFormatError(
        f"the archive has more than {MAX_ARCHIVE_MEMBERS} members", "archive_limit"
    )


def _too_big() -> SkillFormatError:
    return SkillFormatError(
        f"the archive holds more than {MAX_ARCHIVE_BYTES} bytes", "archive_limit"
    )


def read_zip(data: bytes) -> tuple[dict[str, bytes], list[str]]:
    """The regular files of a zip archive, with the limits."""
    files: dict[str, bytes] = {}
    skipped: list[str] = []
    total = 0
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except _ZIP_ERRORS as err:
        msg = f"not a valid zip archive: {err}"
        raise SkillFormatError(msg, "invalid_archive") from err
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise _too_many()
        for info in infos:
            if info.is_dir():
                continue
            path = _safe_member(info.filename)
            # The top 4 bits of the external attributes hold the file type
            # of a Unix entry. 0o12 is a symbolic link.
            unix_type = (info.external_attr >> 28) & 0xF
            if path is None or unix_type not in {0, 0o10}:
                skipped.append(info.filename)
                continue
            if info.file_size > MAX_FILE_BYTES:
                skipped.append(path)
                continue
            try:
                with archive.open(info) as handle:
                    content = handle.read(MAX_FILE_BYTES + 1)
            except _ZIP_ERRORS as err:
                msg = f"cannot read {path} from the zip archive: {err}"
                raise SkillFormatError(msg, "invalid_archive") from err
            total += len(content)
            if total > MAX_ARCHIVE_BYTES:
                raise _too_big()
            if len(content) > MAX_FILE_BYTES:
                skipped.append(path)
                continue
            files[path] = content
    return files, skipped


def gunzip(data: bytes) -> bytes:
    """Decompress gzip data with a hard limit of ``MAX_ARCHIVE_BYTES``.

    The limit applies before any tar parsing, so no header of the archive
    can make the reader hold more than the limit in memory.
    """
    inflater = zlib.decompressobj(wbits=31)
    try:
        out = inflater.decompress(data, MAX_ARCHIVE_BYTES + 1)
    except zlib.error as err:
        msg = f"not valid gzip data: {err}"
        raise SkillFormatError(msg, "invalid_archive") from err
    if len(out) > MAX_ARCHIVE_BYTES or inflater.unconsumed_tail:
        raise _too_big()
    if inflater.unused_data or not inflater.eof:
        msg = "the gzip data is cut or has extra data after its end"
        raise SkillFormatError(msg, "invalid_archive")
    return out


def _tar_size(field: bytes) -> int:
    """The size field of a tar header: octal text or base-256 binary."""
    if field[:1] in {b"\x80", b"\xff"}:
        value = int.from_bytes(field[1:], "big")
        if field[:1] == b"\xff":
            value -= 256 ** (len(field) - 1)
        return value
    text = field.split(b"\0", 1)[0].strip()
    return int(text or b"0", 8)


def check_tar_headers(data: bytes) -> None:
    """Walk the tar headers. Check the member count and the header sizes.

    An extended header (GNU long name or link, pax) holds at most
    ``MAX_TAR_HEADER_BYTES``. ``tarfile`` reads such a header in full.
    """
    offset = 0
    count = 0
    while offset + _BLOCK <= len(data):
        header = data[offset : offset + _BLOCK]
        if header == bytes(_BLOCK):
            return
        count += 1
        if count > MAX_ARCHIVE_MEMBERS * 2:
            raise _too_many()
        try:
            size = _tar_size(header[124:136])
        except ValueError as err:
            msg = f"not a valid tar header: {err}"
            raise SkillFormatError(msg, "invalid_archive") from err
        if size < 0:
            msg = "a tar header has a negative size"
            raise SkillFormatError(msg, "invalid_archive")
        if header[156] in _LONG_HEADERS and size > MAX_TAR_HEADER_BYTES:
            msg = f"an extended tar header is larger than {MAX_TAR_HEADER_BYTES} bytes"
            raise SkillFormatError(msg, "archive_limit")
        offset += _BLOCK + -(-size // _BLOCK) * _BLOCK


def read_tar(data: bytes) -> tuple[dict[str, bytes], list[str]]:
    """The regular files of a gzip-compressed tar archive, with the limits.

    The reader first decompresses the archive with a hard byte limit
    (``gunzip``) and checks the header sizes (``check_tar_headers``). Then
    ``tarfile`` reads the bounded bytes.
    """
    raw = gunzip(data)
    check_tar_headers(raw)
    files: dict[str, bytes] = {}
    skipped: list[str] = []
    count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for member in archive:
                count += 1
                if count > MAX_ARCHIVE_MEMBERS:
                    raise _too_many()
                if member.isdir():
                    continue
                path = _safe_member(member.name)
                if path is None or not member.isreg():
                    skipped.append(member.name)
                    continue
                if member.size > MAX_FILE_BYTES:
                    skipped.append(path)
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    skipped.append(path)
                    continue
                files[path] = handle.read(MAX_FILE_BYTES + 1)
    except SkillFormatError:
        raise
    except (tarfile.TarError, EOFError, OSError, ValueError) as err:
        msg = f"not a valid tar.gz archive: {err}"
        raise SkillFormatError(msg, "invalid_archive") from err
    return files, skipped


def _decode(content: bytes) -> str | None:
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def skill_from_files(
    files: Mapping[str, bytes],
    *,
    folder: str = "",
    skipped: tuple[str, ...] | list[str] = (),
) -> ImportedSkill:
    """Find ``SKILL.md`` in a file tree and parse the skill.

    ``folder`` names the folder of the skill. Empty: the folder of the only
    ``SKILL.md`` in the tree (the shallowest if one is at the top).
    """
    folder = folder.strip("/")
    if not folder:
        found = sorted(
            (p for p in files if posixpath.basename(p) == SKILL_FILE),
            key=lambda p: (p.count("/"), p),
        )
        if not found:
            msg = f"the source has no {SKILL_FILE} file"
            raise SkillFormatError(msg)
        depth = found[0].count("/")
        if len([p for p in found if p.count("/") == depth]) > 1:
            names = ", ".join(posixpath.dirname(p) for p in found[:10])
            msg = (
                f"the source has more than one {SKILL_FILE}. Name the folder "
                f"of the skill in the path: {names}"
            )
            raise SkillFormatError(msg, "ambiguous")
        folder = posixpath.dirname(found[0])
    prefix = folder + "/" if folder else ""
    main = files.get(prefix + SKILL_FILE)
    if main is None:
        msg = f"the folder {folder or '/'} has no {SKILL_FILE} file"
        raise SkillFormatError(msg)
    text = _decode(main)
    if text is None:
        msg = f"{SKILL_FILE} is not UTF-8 text"
        raise SkillFormatError(msg)
    extra: dict[str, str] = {}
    skipped_out = list(skipped)
    for path, content in sorted(files.items()):
        if not path.startswith(prefix) or path == prefix + SKILL_FILE:
            continue
        relative = path[len(prefix) :]
        decoded = _decode(content)
        try:
            check_path(relative)
        except SkillFormatError:
            decoded = None
        if decoded is None or len(content) > MAX_FILE_BYTES:
            skipped_out.append(relative)
            continue
        extra[relative] = decoded
    return ImportedSkill(parse_skill(text, extra), tuple(sorted(set(skipped_out))))


def skill_from_download(data: bytes, *, folder: str = "") -> ImportedSkill:
    """Parse a URL download: a zip, a tar.gz or a ``SKILL.md`` text."""
    if data.startswith(b"PK\x03\x04"):
        files, skipped = read_zip(data)
        return skill_from_files(files, folder=folder, skipped=skipped)
    if data.startswith(b"\x1f\x8b"):
        files, skipped = read_tar(data)
        return skill_from_files(files, folder=folder, skipped=skipped)
    text = _decode(data)
    if text is None:
        msg = f"the download is not a {SKILL_FILE} text, a zip or a tar.gz archive"
        raise SkillFormatError(msg, "invalid_archive")
    return ImportedSkill(parse_skill(text))
