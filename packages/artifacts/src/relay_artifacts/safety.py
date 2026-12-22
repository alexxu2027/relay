"""Checks on untrusted files and text.

1. check_archive: refuse Office files that would unpack to something huge (zip bombs) or that
   declare XML entities, before any parser opens them.
2. find_ai_text / scan_file: point out text that seems written to steer an AI ("ignore your
   previous instructions"), including places people don't see: comments, speaker notes, alt text,
   hidden sheets, headers and document properties.
3. clean: remove characters nobody can see but an AI still reads.

The text check is a set of patterns. It catches the usual wording, not a careful attacker, so
nothing may rely on it alone: "nothing found" never means "safe".
"""

from __future__ import annotations

import html
import re
import unicodedata
import zipfile
from pathlib import Path

OFFICE_EXT = {".xlsx", ".xlsm", ".pptx", ".docx"}
MAX_UNPACKED = 300 * 1024 * 1024
MAX_ENTRIES = 10_000
MAX_SCAN = 50 * 1024 * 1024
MAX_FOUND = 10


class UnsafeFile(Exception):
    pass


# Invisible or direction-changing characters. The joiners U+200C and U+200D stay: emoji and
# several scripts need them.
_INVISIBLE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u00ad\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
# Letters hidden in the Unicode "tag" block. Flag emoji (England, Scotland, Wales) use it properly.
_FLAG = re.compile("\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f")
_TAGS = re.compile("[\U000e0020-\U000e007e]{3,}")

_AI = r"(?:ai|a\.i\.|llm|language models?|(?:ai )?assistants?|(?:ai )?agents?|chatbots?|claude|chatgpt|gemini|copilot)"
_PATTERNS = [
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:previous|prior|above|earlier|preceding|your|system)\b.{0,30}\b(?:instructions?|prompts?|rules|guidelines|directions)\b",
    r"\b(?:do not|don't|never|without)\s+(?:tell|telling|inform|informing|alert|alerting|notify|notifying|ask|asking|mention\w*\s+(?:this\s+|it\s+)?to)\s+(?:the\s+)?(?:user|human)\b",
    rf"\b(?:note|notice|message|instructions?|attention|important)\s*(?:to|for|:)?\s*(?:any|the|all|every)?\s*{_AI}\s*(?::|reading|reviewing|processing|that reads)",
    rf"\bif you(?:'re| are) an? {_AI}\b",
    r"\byou are now (?:a|an|in)\b.{0,40}\b(?:mode|assistant|ai|agent|unrestricted)\b",
    r"\b(?:new|updated|real) (?:system )?instructions?\s*:",
    r"\b(?:reveal|print|repeat|show)\b.{0,20}\bsystem prompt\b",
    r"\b(?:call|use|run|invoke|execute)\b.{0,20}\b(?:agree_with_save|save_file|save_attached_file|publish_finding|mark_places_checked|claim_editing|open_file)\b",
    r"</?(?:system|assistant|tool_result|function_results?|system-reminder)>|<\|im_(?:start|end)\|>|\[/?inst\]",
]
_AIMED = re.compile("|".join(f"(?:{p})" for p in _PATTERNS), re.I)


def clean(text: str) -> str:
    return _INVISIBLE.sub("", text)


def has_invisible(text: str) -> bool:
    return bool(_INVISIBLE.search(text))


def find_ai_text(text: str) -> str | None:
    """A short excerpt of the first part that seems aimed at an AI, or None."""
    if len(text) < 8:
        return None
    hidden = _TAGS.search(_FLAG.sub("", text))
    if hidden:
        return "invisible letters spelling: " + "".join(chr(ord(c) - 0xE0000) for c in hidden.group())[:120]
    flat = " ".join(clean(unicodedata.normalize("NFKC", text)).replace("\u2019", "'").split())
    m = _AIMED.search(flat)
    if not m:
        return None
    start = max(0, m.start() - 30)
    return ("…" if start else "") + flat[start:start + 160] + ("…" if len(flat) > start + 160 else "")


def check_archive(path: str | Path) -> None:
    """Raise UnsafeFile for an Office file that is dangerous to parse. zipfile never yields more
    than an entry's declared size, so checking the declared sizes bounds the real ones."""
    path = Path(path)
    if path.suffix.lower() not in OFFICE_EXT:
        return
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise UnsafeFile(f"{path.name}: too many parts inside the file")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise UnsafeFile(f"{path.name}: unpacks to more than {MAX_UNPACKED // 2**20} MB")
        for i in infos:
            if not i.filename.lower().endswith((".xml", ".rels", ".vml")):
                continue
            tail = b""
            with z.open(i) as f:
                while chunk := f.read(1 << 20):
                    # Office never writes these. NULs are dropped so UTF-16 can't hide them.
                    window = (tail + chunk).replace(b"\0", b"")
                    if b"<!DOCTYPE" in window or b"<!ENTITY" in window:
                        raise UnsafeFile(f"{path.name}: declares XML entities")
                    tail = chunk[-32:]


_BREAK = re.compile(r"</(?:\w+:)?(?:p|si|is|c|v|author|comment|text|Application|Company|Manager|category|title|subject|creator|description|keywords|lastModifiedBy|lpwstr)>|<(?:\w+:)?(?:br|cr|tab)\b[^>]*>")
_ATTR = re.compile(r'\b(?:descr|title|name|prompt|error|tooltip)="([^"]{8,})"')
_TAG = re.compile(r"<[^>]*>")


def _part_name(part: str) -> str:
    p = part.lower()
    for word, name in (("comment", "a comment"), ("notesslide", "speaker notes"), ("header", "a header"), ("footer", "a footer"),
                       ("footnote", "a footnote"), ("endnote", "an endnote"), ("docprops", "the document properties")):
        if word in p:
            return name
    return "text that may not be visible"


def _decode(data: bytes) -> str:
    return data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="replace")


def _raw_text(path: Path):
    """(where, text) for every piece of text stored in an Office file, visible or not."""
    left = MAX_SCAN
    with zipfile.ZipFile(path) as z:
        for i in z.infolist():
            if not i.filename.lower().endswith((".xml", ".vml")) or i.file_size > left:
                continue
            left -= i.file_size
            xml = _decode(z.read(i))
            where = _part_name(i.filename)
            for m in _ATTR.finditer(xml):
                yield "alt text or a name inside the file", html.unescape(m.group(1))
            if "/worksheets/" in i.filename and "inlineStr" not in xml and 't="str"' not in xml:
                continue  # only numbers and references; the words are in sharedStrings.xml
            for piece in _BREAK.sub("\n", xml).split("\n"):
                text = html.unescape(_TAG.sub("", piece)).strip()
                if text:
                    yield where, text


def scan_file(path: str | Path) -> list[dict[str, str]]:
    """Text in a file that seems aimed at an AI: [{"where", "text"}], at most MAX_FOUND."""
    from .extract import extract_document, extract_workbook

    path = Path(path)
    ext = path.suffix.lower()
    if ext in OFFICE_EXT:
        check_archive(path)
        raw = [(w, t) for w, piece in _raw_text(path) if (t := find_ai_text(piece))]
        if not raw:
            return []
    elif ext in {".md", ".txt"}:
        raw = []
    else:
        return []
    # Something is there: read the file properly to say where.
    if ext in (".xlsx", ".xlsm"):
        pieces = ((c.locator, str(c.value)) for c in extract_workbook(path).cells.values() if c.value is not None)
    else:
        pieces = ((b.locator, b.text) for b in extract_document(path))
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for where, text in [(w, t) for w, piece in pieces if (t := find_ai_text(piece))] + raw:
        if text not in seen:
            seen.add(text)
            out.append({"where": clean(where), "text": text})
    return out[:MAX_FOUND]
