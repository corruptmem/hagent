"""Small classic cross-reference table fixtures for media tests."""

from __future__ import annotations


def stream_object(data: bytes, entries: bytes = b"") -> bytes:
    return (
        b"<< /Length %d %s >>\nstream\n" % (len(data), entries) + data + b"\nendstream"
    )


def plain_pdf(objects: list[bytes], trailer_entries: bytes = b"") -> bytes:
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    xref = b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    xref += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    trailer = b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        trailer_entries,
        len(pdf),
    )
    return bytes(pdf + xref + trailer)
