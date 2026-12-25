"""Pictures inside decks and write-ups, and the numbers an AI read off them.

Relay can't see what a picture shows. It finds the pictures, hands one to a person's own AI, and
turns what that AI reports into blocks the ordinary checks understand. Such numbers carry
`read_by`, and the checks never treat them as certain.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .extract import DocBlock
from .safety import check_archive

MAX_PICTURES = 200
MAX_BYTES = 2 * 1024 * 1024  # what an AI app can be expected to accept in one answer
SMALL = 0.015  # share of the slide; logos and icons are under this
SMALL_EMU = 914400 * 914400 // 2  # Word has no slide to compare with: half a square inch
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


@dataclass(frozen=True)
class Picture:
    id: str  # changes when the picture or its crop changes, and only then
    locator: str  # "slide 3, [picture 1]" or "[picture 2]"
    places: str  # "slides 3, 5" for people
    kind: str  # image/png, or "" when no AI app can show this format
    size: int
    crop: tuple[float, float, float, float]  # share cut off at the left, top, right and bottom


def _kind(data: bytes) -> str:
    """By content, not by name."""
    for start, kind in ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif")):
        if data.startswith(start):
            return kind
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else ""


def _crop(element) -> tuple[float, float, float, float]:
    r = next(element.iter(f"{_A}srcRect"), None)

    def side(k: str) -> float:
        try:
            return min(max(int(r.get(k, 0)) / 100_000, 0.0), 1.0)
        except ValueError:
            return 0.0

    return (0.0, 0.0, 0.0, 0.0) if r is None else (side("l"), side("t"), side("r"), side("b"))


def _blob(part, element) -> bytes | None:
    """The picture's bytes, or None for one that's only linked to or missing."""
    blip = next(element.iter(f"{_A}blip"), None)
    rid = blip.get(f"{_R}embed") if blip is not None else None
    rel = part.rels.get(rid) if rid else None
    return None if rel is None or rel.is_external else rel.target_part.blob


def _in_deck(path: Path):
    from pptx import Presentation

    prs = Presentation(str(path))
    whole = (prs.slide_width or 1) * (prs.slide_height or 1)

    def walk(shapes, scale: float):
        for s in shapes:
            tag = s._element.tag
            if tag.endswith("}grpSp"):
                x = s._element.find(f".//{_A}xfrm/{_A}chExt")
                inner = int(x.get("cx", 0)) * int(x.get("cy", 0)) if x is not None else 0
                yield from walk(s.shapes, scale * (s.width or 0) * (s.height or 0) / inner if inner else scale)
            elif tag.endswith("}pic"):
                yield s._element, scale * (s.width or 0) * (s.height or 0) / whole

    for n, slide in enumerate(prs.slides, 1):
        k = 0
        for element, share in walk(slide.shapes, 1.0):
            if share and share < SMALL:
                continue
            k += 1
            yield f"slide {n}, [picture {k}]", n, _blob(slide.part, element), _crop(element)


def _in_write_up(path: Path):
    from docx import Document

    doc, k = Document(str(path)), 0
    for drawing in doc.element.body.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}drawing"):
        if any(a.tag.endswith("}Fallback") for a in drawing.iterancestors()):
            continue  # Word stores some drawings twice, for older versions
        for pic in (e for e in drawing.iter() if isinstance(e.tag, str) and e.tag.endswith("/picture}pic")):
            ext = pic.find(f".//{_A}xfrm/{_A}ext")
            if ext is not None and 0 < int(ext.get("cx", 0)) * int(ext.get("cy", 0)) < SMALL_EMU:
                continue
            k += 1
            yield f"[picture {k}]", k, _blob(doc.part, pic), _crop(pic)


def _all(path: Path) -> list[tuple[Picture, bytes]]:
    check_archive(path)
    ext = path.suffix.lower()
    if ext not in (".pptx", ".docx"):
        return []
    found: dict[str, list] = {}
    for locator, n, data, crop in (_in_deck if ext == ".pptx" else _in_write_up)(path):
        data = data or b""
        key = hashlib.sha256(data + repr(crop).encode() + (b"" if data else locator.encode())).hexdigest()
        if key in found:
            found[key][1].append(n)  # the same picture again: read it once
        elif len(found) < MAX_PICTURES:
            found[key] = [locator, [n], data, crop]
    out = []
    for key, (locator, where, data, crop) in found.items():
        where = sorted(set(where))
        if ext == ".pptx":
            places = f"{'slide' if len(where) == 1 else 'slides'} {', '.join(map(str, where))}"
        else:
            places = f"picture {', '.join(map(str, where))}"
        out.append((Picture(key, locator, places, _kind(data), len(data), crop), data))
    return out


def list_pictures(path: str | Path) -> list[Picture]:
    """The pictures worth reading, without logos and icons. The same picture twice counts once."""
    return [p for p, _ in _all(Path(path))]


def picture_bytes(path: str | Path, picture_id: str) -> bytes:
    return next((d for p, d in _all(Path(path)) if p.id == picture_id), b"")


_PLACE = re.compile(r"\[(picture \d+)\](?: r\d+c\d+)?$")


def plain_place(locator: str) -> str | None:
    """ "slide 3, [picture 1] r2c2" as people say it, or None when it isn't in a picture."""
    m = _PLACE.search(locator)
    return None if m is None else (locator[: m.start()].replace(",", "") + m[1])


def in_picture(locator: str, picture_locator: str) -> bool:
    return locator.startswith(f"{picture_locator} r")


def picture_blocks(document: str, locator: str, title: str, numbers: list[dict], read_by: str) -> list[DocBlock]:
    """What an AI read, laid out like a table: names down the side, their numbers next to them.
    Two ends of one bar share a row, so the bar's name is only looked at once. Rows and columns
    are numbered by what they say, not by order: the next AI may list the same numbers differently,
    and a place people ticked must keep its name. A number can carry its own "read_by"."""
    rows: dict[str, list[dict]] = {}
    for n in numbers:
        rows.setdefault(", ".join(x for x in (n.get("label", ""), n.get("period", "")) if x), []).append(n)
    out = [DocBlock(document, f"{locator} r1c1", title, read_by)] if title else []
    for name, cells in rows.items():
        r = _numbered(name)
        out += [DocBlock(document, f"{locator} r{r}c1", name, read_by)] if name else []
        out += [DocBlock(document, f"{locator} r{r}c{_numbered(n['text'])}", n["text"], n.get("read_by") or read_by) for n in cells]
    return out


def _numbered(text: str) -> int:
    return 2 + int(hashlib.sha256(text.casefold().encode("utf-8", "replace")).hexdigest()[:12], 16)


__all__ = ["MAX_BYTES", "Picture", "in_picture", "list_pictures", "picture_blocks", "picture_bytes", "plain_place"]
