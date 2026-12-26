"""Labels written inside the photo itself (XMP), so any photo program can read them: Lightroom, Windows Explorer,
digiKam, Google Drive search. The picture data is never re-encoded: only a metadata segment is added or replaced.
"""
from __future__ import annotations

import struct
from xml.sax.saxutils import escape

XMP_NS = b"http://ns.adobe.com/xap/1.0/\x00"


def stars(score: int) -> int:
    return 5 if score >= 85 else 4 if score >= 70 else 3 if score >= 55 else 2 if score >= 40 else 1


def packet(*, title: str = "", description: str = "", keywords: list[str] = (), people: list[str] = (),
           score: int = 0, taken: str = "", event: str = "") -> bytes:
    def bag(tag: str, items) -> str:
        items = [str(i) for i in items if i]
        return (f"<{tag}><rdf:Bag>" + "".join(f"<rdf:li>{escape(i)}</rdf:li>" for i in items)
                + f"</rdf:Bag></{tag}>") if items else ""

    def alt(tag: str, text: str) -> str:
        return f'<{tag}><rdf:Alt><rdf:li xml:lang="x-default">{escape(text)}</rdf:li></rdf:Alt></{tag}>' if text else ""
    body = (alt("dc:title", title) + alt("dc:description", description) + bag("dc:subject", keywords)
            + bag("Iptc4xmpExt:PersonInImage", people) + alt("Iptc4xmpExt:Event", event)
            + f"<xmp:Rating>{stars(score)}</xmp:Rating>"
            + (f"<photoshop:DateCreated>{escape(taken)}</photoshop:DateCreated>" if taken else "")
            + f"<anantam:Score>{int(score)}</anantam:Score>")
    return ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
            '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
            'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" '
            'xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" xmlns:anantam="urn:anantam:photo">'
            + body + '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>').encode("utf-8")


def with_xmp(jpeg: bytes, xmp: bytes) -> bytes:
    """The same JPEG with this XMP. Raises ValueError when it isn't a JPEG or the labels don't fit."""
    if jpeg[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    segment = XMP_NS + xmp
    if len(segment) + 2 > 0xFFFF:
        raise ValueError("labels too long")
    head, at = [], 2
    while at + 4 <= len(jpeg) and jpeg[at] == 0xFF and 0xE0 <= jpeg[at + 1] <= 0xEF:
        size = struct.unpack(">H", jpeg[at + 2:at + 4])[0]
        if size < 2:
            raise ValueError("damaged JPEG")
        if not (jpeg[at + 1] == 0xE1 and jpeg[at + 4:at + 4 + len(XMP_NS)] == XMP_NS):
            head.append(jpeg[at:at + 2 + size])
        at += 2 + size
    first = [s for s in head if s[1] == 0xE0 or s[4:10] == b"Exif\x00\x00"]       # JFIF and Exif come first
    rest = [s for s in head if s not in first]
    ours = b"\xff\xe1" + struct.pack(">H", len(segment) + 2) + segment
    return b"\xff\xd8" + b"".join(first) + ours + b"".join(rest) + jpeg[at:]


def read_xmp(jpeg: bytes) -> str:
    start = jpeg.find(XMP_NS)
    if start < 0:
        return ""
    size = struct.unpack(">H", jpeg[start - 2:start])[0]
    return jpeg[start + len(XMP_NS):start - 2 + size].decode("utf-8", "replace")
