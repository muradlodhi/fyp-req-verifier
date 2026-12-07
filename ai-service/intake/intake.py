"""Intake Agent: validate -> hash -> extract -> clean -> assemble -> chunk -> detect -> check.

Design rules
------------
* No LLM calls. Everything is deterministic Python.
* Uploaded documents are untrusted DATA. Nothing in them is ever evaluated,
  executed or followed. Suspicious text is kept as normal text and flagged.
* raw_text is the CLEANED text. Cleaning happens per block BEFORE the text is
  assembled, and offsets are recorded while assembling, so they are never
  remapped. Chunk text is always sliced from raw_text.
* Nothing is dropped silently. Every removed line (header, footer, page number,
  unreadable glyphs, hidden DOCX text) is counted in the extraction report.
"""
from __future__ import annotations

import codecs
import hashlib
import io
import re
import unicodedata
import uuid
import zipfile
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Optional

import docx
import pdfplumber
from charset_normalizer import from_bytes
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from .schemas import Chunk, Detected, ExtractionReport, NormalizedDoc, PageStat, RemovedLine

# --------------------------------------------------------------------------
# Limits
# --------------------------------------------------------------------------
MAX_BYTES = 10 * 1024 * 1024  # 10 MB upload limit
MAX_PDF_PAGES = 300
MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024  # zip-bomb guard for DOCX
MAX_UPLOADED_BY = 200
MAX_CHUNK_CHARS = 1500  # target maximum for a chunk
HARD_MAX_CHUNK_CHARS = 2500  # a requirement block or one table row may go up to this
MIN_CHUNK_CHARS = 400  # shorter paragraphs are merged with neighbours in the same section
ALLOWED_SOURCE_TYPES = ("client_brief", "freelancer_srs")
_EXT_TO_KIND = {".pdf": "pdf", ".docx": "docx", ".txt": "text", ".md": "text"}

# Coverage thresholds
_MIN_RETENTION = 0.85
_MAX_EMPTY_PAGE_SHARE = 0.10
_MIN_TEXT_PAGE_SHARE = 0.20


# --------------------------------------------------------------------------
# Errors (the router maps status_code to the HTTP response)
# --------------------------------------------------------------------------
class IntakeError(Exception):
    status_code = 400
    code = "invalid_input"


class InvalidInputError(IntakeError):
    code = "invalid_input"


class EmptyFileError(IntakeError):
    code = "empty_file"


class UnsupportedFileError(IntakeError):
    code = "unsupported_file"


class InvalidFileError(IntakeError):
    code = "corrupt_file"


class EncryptedFileError(IntakeError):
    code = "encrypted_file"


class FileTooLargeError(IntakeError):
    status_code = 413
    code = "file_too_large"


# --------------------------------------------------------------------------
# Cleaning
# --------------------------------------------------------------------------
# Invisible characters often used to hide text or confuse parsers.
# U+200C / U+200D (ZWNJ / ZWJ) are deliberately KEPT: Urdu/Persian need them.
_INVISIBLE = set(
    "​‎‏‪‫‬‭‮⁠"
    "⁦⁧⁨⁩﻿­"
)
_BENIGN_INVISIBLE = {"­"}  # soft hyphen: removed, but not worth a warning
_TRANSLATE = {
    ord("ﬀ"): "ff",
    ord("ﬁ"): "fi",
    ord("ﬂ"): "fl",
    ord("ﬃ"): "ffi",
    ord("ﬄ"): "ffl",
    ord("\x0b"): " ",
    ord("\x0c"): " ",
}
# Word/PDF "Symbol" and "Wingdings" bullets live in the Private Use Area
# (U+F0B7 is the usual one). At the start of a line they become a real bullet.
_PUA_BULLET_RE = re.compile(r"^[]\s*")


class _Cleaner:
    """Normalises text line by line and counts removed invisible characters.

    Line breaks are kept. Only whitespace WITHIN a line is collapsed.
    """

    def __init__(self) -> None:
        self.removed = 0

    def line(self, s: str) -> str:
        s = unicodedata.normalize("NFC", s).translate(_TRANSLATE)
        out = []
        for ch in s:
            if ch in _INVISIBLE:
                if ch not in _BENIGN_INVISIBLE:
                    self.removed += 1
                continue
            if unicodedata.category(ch) == "Cc" and ch not in "\t\n":
                self.removed += 1
                continue
            out.append(ch)
        s = re.sub(r"[^\S\n]+", " ", "".join(out))  # any whitespace except \n -> " "
        parts = [_PUA_BULLET_RE.sub("• ", p.strip()) for p in s.split("\n")]
        return "\n".join(p.strip() for p in parts).strip()


def _count_chars(s: str) -> int:
    """Characters that matter for coverage: not whitespace, not table separators."""
    return sum(1 for ch in s if not ch.isspace() and ch != "|")


# --------------------------------------------------------------------------
# Heuristics shared by the extractors
# --------------------------------------------------------------------------
_LIST_RE = re.compile(
    r"^(?:[-*•●▪◦‣–—]|\d{1,3}[.)]|[a-z][.)]"
    r"|\(\d{1,3}\)|\([a-z]\))\s+\S"
)
_NUMBERED_RE = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S")
_NUMBER_PREFIX_RE = re.compile(r"^\d+(?:\.\d+)*\.?\s+")
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_SECTION_WORDS_RE = re.compile(
    r"\b(overview|introduction|vision|glossary|definitions?|terminology|use[\s-]?cases?"
    r"|requirements?|scope|purpose|background|stakeholders?|features?|constraints?"
    r"|assumptions?|goals?|objectives?|functional|non-functional|summary)\b",
    re.I,
)

# --- requirement structure -------------------------------------------------
_ID_TOKEN = r"[A-Z]{1,5}[-_]?\d{1,4}(?:\.\d{1,3})*"
# "ID: FR6", "Requirement ID: REQ-001", "Identifier: UC3"
_ID_LINE_RE = re.compile(
    rf"^(?:(?:Requirement|Req\.?)\s*)?(?:ID|Id|Identifier)\s*[:#.]\s*({_ID_TOKEN})(?![\w])"
)
# "FR1: The system shall ...", "[REQ-12] Users can ...", "UC3 - Login"
_INLINE_ID_RE = re.compile(
    r"^\[?((?:[A-Z]{2,5})[-_]?\d{1,4}(?:\.\d{1,3})*)\]?\s*[:.)–—-]\s+\S"
)
_TAG_LINE_RE = re.compile(r"^TAG\s*:\s*\S")
_FEATURE_LINE_RE = re.compile(r"^Feature\s*:")
_FIELD_RE = re.compile(
    r"^(?:TITLE|DESC(?:RIPTION)?|RAT(?:IONALE)?|DEP(?:ENDENC(?:Y|IES))?|TAG|GIST|SCALE"
    r"|METER|MUST|PLAN|WISH|PAST|TREND|RECORD|DEFINED|AUTHORITY|PRIORITY|SOURCE|STATUS"
    r"|TYPE|OWNER|ACCEPTANCE(?:\s+CRITERIA)?|FIT\s+CRITERION|PRE-?CONDITIONS?"
    r"|POST-?CONDITIONS?|ACTORS?|MAIN\s+FLOW|ALTERNATIVE\s+FLOWS?)\s*:",
    re.I,
)
_DEP_LINE_RE = re.compile(r"^DEP(?:ENDENC(?:Y|IES))?\s*:", re.I)
_GHERKIN_KW_RE = re.compile(
    r"^(?:(?:Feature|Scenario(?:\s+Outline)?|Background|Examples|Rule)\s*:|(?:Given|When|Then|And|But)\b)"
)
_GHERKIN_TRIGGER_RE = re.compile(
    r"^(?:(?:Feature|Scenario(?:\s+Outline)?|Background|Examples)\s*:|Given\b)"
)
_TOC_LINE_RE = re.compile(r"(?:[.…]\s?){4,}\s*(?:\d{1,4}|[ivxlcdm]{1,6})\s*$", re.I)
_TOC_HEADING_RE = re.compile(r"^(?:table\s+of\s+contents|contents|list\s+of\s+(?:figures|tables))$", re.I)
_APPENDIX_RE = re.compile(r"^(?:appendix|annex|attachment)\b", re.I)
_BODY_START_RE = re.compile(
    r"^(?:1(?:\.0)?\.?\s+\S|(?:\d+(?:\.\d+)*\.?\s+)?(?:introduction|purpose|overview|scope"
    r"|background|executive\s+summary|vision)\b)",
    re.I,
)
_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.|Table|Diagram|Chart)\s+\d", re.I)

# Requirement IDs that may be referenced anywhere. A prefix counts if it is
# well known or if the document defines at least one ID with it.
_KNOWN_PREFIXES = {
    "FR", "NFR", "QR", "REQ", "UR", "SR", "BR", "UC", "US", "CR", "TR", "PR", "DR",
    "IR", "SYS", "SEC", "PERF", "NF", "SRS", "FN", "RQ",
}
_REF_RE = re.compile(r"(?<![\w-])([A-Z]{1,5})[-_]?\d{1,4}(?:\.\d{1,3})*(?!\w)")

_INJECTION_RE = re.compile(
    r"""
      \b(?:ignore|disregard|forget|override|bypass)\s+
          (?:all|any|every|everything|the\s+above|previous|prior|earlier|preceding|your|these|those)\b
          [\w\s,]{0,40}?\b(?:instructions?|prompts?|rules|guidelines|directions|constraints)\b
    | \b(?:reveal|show|print|repeat|output)\s+(?:me\s+)?(?:your|the)\s+
          (?:system\s+|hidden\s+|initial\s+)?(?:prompt|instructions)\b
    | \bnew\s+instructions?\s*:
    | \byou\s+are\s+now\s+(?:a|an|in|the)\b
    | \bsystem\s*prompt\b
    | \bdeveloper\s+mode\b
    | \bjailbreak\b
    | \b(?:mark|set|treat|label|approve)\s+(?:all|every|each)\s+(?:the\s+)?requirements?
          \s+(?:as\s+)?(?:approved|verified|satisfied|passed|met)\b
    """,
    re.I | re.X,
)


def _has_injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(text))


def _heading_text(block_text: str) -> str:
    return re.sub(r"^#{1,6}\s*", "", block_text).strip().rstrip(":").strip()


def _starts_requirement(line: str) -> bool:
    return bool(
        _ID_LINE_RE.match(line)
        or _INLINE_ID_RE.match(line)
        or _TAG_LINE_RE.match(line)
        or _FEATURE_LINE_RE.match(line)
    )


def _is_structural(line: str) -> bool:
    """Lines that carry requirement structure and must never become headings."""
    return bool(
        _starts_requirement(line)
        or _FIELD_RE.match(line)
        or _GHERKIN_KW_RE.match(line)
        or _TOC_LINE_RE.search(line)
        or _CAPTION_RE.match(line)
    )


def _heading_level(text: str) -> Optional[int]:
    """Level from the text itself: '#'s, '3.2.1' numbering or 'Appendix'. None if unknown."""
    m = re.match(r"^(#{1,6})\s", text)
    if m:
        return len(m.group(1))
    m = re.match(r"^(\d+(?:\.\d+)*)\.?\s", text)
    if m:
        return m.group(1).count(".") + 1
    if _APPENDIX_RE.match(text):
        return 1
    return None


def _looks_like_heading(line: str) -> bool:
    """Conservative heading test for plain text. Only used on isolated lines."""
    if len(line) > 80 or not line or line[-1] in ".!?;,":
        return False
    if _is_structural(line):
        return False
    words = line.split()
    if not words or len(words) > 10:
        return False
    letters = [c for c in line if c.isalpha()]
    if not letters:
        return False
    if _MD_HEADING_RE.match(line):
        return True
    if _NUMBERED_RE.match(line):
        rest = _NUMBER_PREFIX_RE.sub("", line)
        return rest[:1].isupper() and len(rest.split()) <= 8
    if _LIST_RE.match(line):
        return False
    if len(letters) >= 3 and line.upper() == line:
        return True
    if len(words) <= 6 and _SECTION_WORDS_RE.search(line):
        return True
    titled = sum(1 for w in words if w[:1].isupper())
    return len(words) <= 6 and titled / len(words) >= 0.6


def _join_block_lines(lines: list[str], hard: Optional[list[bool]] = None) -> str:
    """Join the lines of one block.

    * 'exam-' + 'ple' -> 'example' when the next line continues in lowercase.
    * A line break is KEPT before field labels (TITLE:, DESC:, DEP: ...),
      requirement starts, bullets, and every Gherkin line (Feature/Scenario/
      Given/When/Then/And), unless that line is a lowercase continuation.
    * A line break is also kept where `hard` says the previous line ended early
      (PDF: it stopped well before the right margin, so it was not wrapped).
    * Other wrapped lines are joined with a single space.
    """
    out = lines[0]
    gherkin = bool(_GHERKIN_TRIGGER_RE.match(lines[0]))
    for k, nxt in enumerate(lines[1:], start=1):
        if _GHERKIN_TRIGGER_RE.match(nxt):
            gherkin = True
        if re.search(r"[^\W\d_]-$", out) and nxt[:1].islower():
            out = out[:-1] + nxt
        elif hard is not None and hard[k]:
            out = out + "\n" + nxt
        elif nxt[:1].islower():
            out = out + " " + nxt
        elif gherkin or _FIELD_RE.match(nxt) or _starts_requirement(nxt) or _LIST_RE.match(nxt):
            out = out + "\n" + nxt
        else:
            out = out + " " + nxt
    return out


@dataclass
class Block:
    text: str
    kind: str  # heading | paragraph | list | table
    page: Optional[int] = None
    level: Optional[int] = None  # headings only; None = one level below the current section


# --------------------------------------------------------------------------
# Extraction report (collected while extracting, turned into the model at the end)
# --------------------------------------------------------------------------
@dataclass
class _Report:
    pages_total: int = 0
    chars_raw: int = 0
    removed_chars: int = 0
    per_page: list = field(default_factory=list)  # [page, chars_raw, chars_final]
    removed: dict = field(default_factory=dict)  # (reason, key) -> [example, count]

    def remove(self, text: str, reason: str, key: Optional[str] = None) -> None:
        k = (reason, key if key is not None else _norm_for_repeat(text))
        if k in self.removed:
            self.removed[k][1] += 1
        else:
            self.removed[k] = [_redact(text)[0][:200], 1]
        self.removed_chars += _count_chars(text)

    def removed_lines(self) -> list[RemovedLine]:
        return [
            RemovedLine(text=example, count=count, reason=reason)
            for (reason, _), (example, count) in self.removed.items()
        ]


def _norm_for_repeat(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text.lower())).strip()


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------
def _clean_filename(filename: str) -> str:
    if not isinstance(filename, str):
        raise InvalidInputError("filename is required")
    name = filename.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch) != "Cc").strip()
    if not name:
        raise InvalidInputError("filename is required")
    return name[:255]


def _detect_kind(data: bytes) -> str:
    """Look at the CONTENT, not the extension: pdf | zip | text | binary."""
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        return "zip"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "text"
    if b"\x00" in data:
        return "binary"
    return "text"


def _check_docx_zip(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            if "word/document.xml" not in names:
                raise UnsupportedFileError("file is a ZIP archive but not a DOCX document")
            if "word/vbaProject.bin" in names:
                raise UnsupportedFileError("documents containing macros are not accepted")
            if sum(i.file_size for i in infos) > MAX_DOCX_UNCOMPRESSED:
                raise UnsupportedFileError("DOCX expands to an unsafe size")
    except zipfile.BadZipFile as exc:
        raise InvalidFileError("DOCX file is corrupt") from exc


def _validate(data: bytes, filename: str, source_type: str, uploaded_by: str):
    if source_type not in ALLOWED_SOURCE_TYPES:
        raise InvalidInputError(
            f"source_type must be one of {list(ALLOWED_SOURCE_TYPES)}, got {source_type!r}"
        )
    if not isinstance(uploaded_by, str) or not uploaded_by.strip():
        raise InvalidInputError("uploaded_by is required")
    uploaded_by = uploaded_by.strip()
    if len(uploaded_by) > MAX_UPLOADED_BY:
        raise InvalidInputError("uploaded_by is too long")
    name = _clean_filename(filename)
    ext = PurePosixPath(name).suffix.lower()
    if ext not in _EXT_TO_KIND:
        raise UnsupportedFileError(f"unsupported file type {ext or '(none)'}; use .pdf, .docx, .txt or .md")
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        raise EmptyFileError("file is empty")
    if len(data) > MAX_BYTES:
        raise FileTooLargeError(f"file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    detected = _detect_kind(bytes(data))
    expected = _EXT_TO_KIND[ext]
    ok = (detected == "pdf" and expected == "pdf") or (
        detected == "zip" and expected == "docx"
    ) or (detected == "text" and expected == "text")
    if not ok:
        raise UnsupportedFileError(
            f"file content does not match its {ext} extension (looks like {detected})"
        )
    if expected == "docx":
        _check_docx_zip(bytes(data))
    return name, uploaded_by, expected


# --------------------------------------------------------------------------
# Text / Markdown extraction
# --------------------------------------------------------------------------
def _decode_text(data: bytes) -> tuple[str, str]:
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig"), "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError as exc:
            raise InvalidFileError("could not decode text file") from exc
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        match = from_bytes(data).best()
        if match is None:
            raise InvalidFileError("could not decode text file") from None
        return str(match), match.encoding


def _lines_to_blocks(lines: list[str]) -> list[Block]:
    groups: list[list[str]] = []
    cur: list[str] = []
    for line in lines:
        if line == "":
            if cur:
                groups.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        groups.append(cur)

    blocks: list[Block] = []
    for g in groups:
        if all(l.startswith("|") for l in g):
            blocks.append(Block("\n".join(g), "table"))
            continue
        start = 0
        if _looks_like_heading(g[0]) and (len(g) == 1 or _LIST_RE.match(g[1])):
            blocks.append(Block(g[0], "heading", level=_heading_level(g[0]) or 1))
            start = 1
        pending: Optional[tuple[str, list[str]]] = None

        def flush() -> None:
            nonlocal pending
            if pending:
                blocks.append(Block(_join_block_lines(pending[1]), pending[0]))
                pending = None

        for line in g[start:]:
            if _MD_HEADING_RE.match(line):
                flush()
                blocks.append(Block(line, "heading", level=_heading_level(line)))
            elif _LIST_RE.match(line):
                flush()
                pending = ("list", [line])
            elif _starts_requirement(line) and not (
                pending and pending[0] == "paragraph"
                and (_TAG_LINE_RE.match(line) or _FEATURE_LINE_RE.match(line))
                and _ID_LINE_RE.match(pending[1][0])
            ):
                flush()
                pending = ("paragraph", [line])
            elif pending is None or (pending[0] == "list" and _FIELD_RE.match(line)):
                flush()
                pending = ("paragraph", [line])
            else:
                pending[1].append(line)
        flush()
    return blocks


def _extract_text(data: bytes, cleaner: _Cleaner, warnings: list[str], rep: _Report) -> list[Block]:
    text, encoding = _decode_text(data)
    control = sum(1 for ch in text if unicodedata.category(ch) == "Cc" and ch not in "\r\n\t\x0b\x0c")
    if text and control / len(text) > 0.05:
        raise UnsupportedFileError("file looks binary, not text")
    if encoding not in ("utf-8", "ascii"):
        warnings.append(f"text was decoded as {encoding}, not UTF-8; check special characters")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    rep.chars_raw = _count_chars(text)
    lines = [cleaner.line(l) for l in text.split("\n")]
    return _lines_to_blocks(lines)


# --------------------------------------------------------------------------
# DOCX extraction
# --------------------------------------------------------------------------
_HEADING_STYLE_RE = re.compile(r"^(?:heading\s*(\d+)|title|subtitle)$", re.I)


def _extract_docx(data: bytes, cleaner: _Cleaner, warnings: list[str], rep: _Report) -> list[Block]:
    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:  # python-docx raises several different types
        raise InvalidFileError("could not read DOCX file") from exc

    blocks: list[Block] = []
    hidden_chunks: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, document)
            if any(r.font.hidden for r in para.runs):
                hidden = [r.text for r in para.runs if r.font.hidden]
                hidden_chunks.extend(hidden)
                for h in hidden:
                    if h.strip():
                        rep.chars_raw += _count_chars(h)
                        rep.remove(h.strip(), "hidden_text", key="hidden")
                text = "".join(r.text for r in para.runs if not r.font.hidden)
            else:
                text = para.text
            rep.chars_raw += _count_chars(text)
            text = cleaner.line(text)  # soft line breaks (<w:br/>) are kept as "\n"
            if not text:
                continue
            style = para.style.name if para.style is not None else ""
            ppr = para._p.pPr
            m = _HEADING_STYLE_RE.match(style or "")
            if m:
                level = int(m.group(1)) if m.group(1) else (1 if style.lower() == "title" else 2)
                blocks.append(Block(text, "heading", level=level))
            elif (style or "").lower().startswith("list") or (
                ppr is not None and ppr.numPr is not None
            ):
                blocks.append(Block(text if _LIST_RE.match(text) else "- " + text, "list"))
            else:
                blocks.append(Block(text, "paragraph"))
        elif tag == "tbl":
            table = Table(child, document)
            rows = []
            for row in table.rows:
                seen: list = []
                cells: list[str] = []
                for cell in row.cells:
                    if any(cell._tc is s for s in seen):  # merged cell repeats
                        continue
                    seen.append(cell._tc)
                    rep.chars_raw += _count_chars(cell.text)
                    cells.append(cleaner.line(cell.text.replace("\n", " ")))
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append(Block("\n".join(rows), "table"))
    if hidden_chunks:
        warnings.append("hidden text in the DOCX was skipped")
        if _has_injection(" ".join(hidden_chunks)):
            warnings.append("possible prompt injection text detected")
    return blocks


# --------------------------------------------------------------------------
# PDF extraction
# --------------------------------------------------------------------------
@dataclass
class _Line:
    text: str
    top: float
    bottom: float
    size: float
    bold: bool
    margin: bool = False  # True if the line sits in the top/bottom page margin
    table_rows: Optional[list[str]] = None  # set for a whole extracted table
    x0: float = 0.0
    x1: float = 0.0


_MARGIN_FRACTION = 0.09
_CID_RE = re.compile(r"\(cid:\d+\)")
_PAGE_NUM_RE = re.compile(
    r"^[-–—\s]*(?:page\s+)?(?:\d{1,4}|[ivxlcdm]{1,7})(?:\s*(?:of|/)\s*\d{1,4})?[-–—\s]*$",
    re.I,
)
# A header/footer candidate is never removed if it looks like real content.
_CONTENT_SIGNAL_RE = re.compile(
    r"\b(?:shall|must|should|will|may|can|could|would)\b|(?<![\w-])(?:"
    + "|".join(sorted(_KNOWN_PREFIXES, key=len, reverse=True))
    + r")[-_]?\d",
    re.I,
)


def _clean_pdf_text(raw_text: str, cleaner: _Cleaner) -> tuple[str, int]:
    """Clean one PDF line. Returns (text, number of unmapped glyphs dropped)."""
    text = cleaner.line(raw_text)
    # Fonts without a text mapping come out as "(cid:127)". At the start of a
    # line that is almost always a bullet glyph.
    text = _CID_RE.sub("•", text, count=1) if _CID_RE.match(text) else text
    unmapped = len(_CID_RE.findall(text))
    if unmapped:
        text = cleaner.line(_CID_RE.sub("", text))
    return text, unmapped


def _inside(line: dict, bbox: tuple) -> str:
    """'in', 'out' or 'partial' for a text line against a table bbox."""
    x0, top, x1, bottom = bbox
    mid = (float(line["top"]) + float(line["bottom"])) / 2
    if not (top - 1 <= mid <= bottom + 1):
        return "out"
    lx0, lx1 = float(line["x0"]), float(line["x1"])
    if lx1 <= x0 or lx0 >= x1:
        return "out"
    return "in" if (lx0 >= x0 - 2 and lx1 <= x1 + 2) else "partial"


def _pdf_tables(page, raw_lines: list[dict], cleaner: _Cleaner):
    """Extract real tables. Returns (accepted [(bbox, rows)], found_any, fallbacks).

    A table is only used if it has at least 2 rows and 2 columns and its cell
    text matches the text lines it replaces. Otherwise the original lines are
    kept (no text is lost or duplicated).
    """
    accepted: list[tuple[tuple, list[str]]] = []
    found = False
    fallbacks = 0
    try:
        tables = page.find_tables()
    except Exception:
        return accepted, found, 1
    for t in tables:
        try:
            grid = t.extract()
        except Exception:
            fallbacks += 1
            continue
        ncols = max((sum(1 for c in r if c and c.strip()) for r in grid), default=0)
        rows: list[str] = []
        cell_chars = 0
        for r in grid:
            cells = []
            for c in r:
                if not c:
                    continue
                txt, _ = _clean_pdf_text(c.replace("\n", " "), cleaner)
                if txt:
                    cells.append(txt)
                    cell_chars += _count_chars(txt)
            if cells:
                rows.append(" | ".join(cells))
        if len(rows) < 2 or ncols < 2:
            continue  # a box around a paragraph or a row of captions: not a table
        found = True
        bbox = tuple(float(v) for v in t.bbox)
        where = [_inside(l, bbox) for l in raw_lines]
        line_chars = sum(
            _count_chars(_clean_pdf_text(l["text"], cleaner)[0])
            for l, w in zip(raw_lines, where)
            if w == "in"
        )
        if "partial" in where or line_chars == 0 or abs(cell_chars - line_chars) > 0.05 * line_chars + 2:
            fallbacks += 1
            continue
        accepted.append((bbox, rows))
    return accepted, found, fallbacks


@dataclass
class _PageResult:
    lines: list[_Line]
    chars_raw: int
    unmapped: int = 0
    tables_found: bool = False
    table_fallbacks: int = 0


def _pdf_page_lines(page, page_no: int, cleaner: _Cleaner, rep: _Report) -> _PageResult:
    """Read one PDF page into lines. Tables become a single line with table_rows."""
    height = float(page.height)
    raw_lines = page.extract_text_lines(strip=True, return_chars=True)
    chars_raw = sum(_count_chars(r["text"]) for r in raw_lines)
    tables, found, fallbacks = _pdf_tables(page, raw_lines, cleaner)

    lines: list[_Line] = []
    unmapped = 0
    for raw in raw_lines:
        if any(_inside(raw, bbox) == "in" for bbox, _ in tables):
            continue
        text, n = _clean_pdf_text(raw["text"], cleaner)
        unmapped += n
        if not text:
            if _count_chars(raw["text"]):
                rep.remove(raw["text"], "unreadable_characters", key="unreadable")
            continue
        chars = [c for c in raw.get("chars", []) if c["text"].strip()]
        size = max((c["size"] for c in chars), default=0.0)
        # Mostly-bold counts as bold: "3.2.2.2 Functional requirement 2.2" has a non-bold "2.2".
        bold = bool(chars) and sum("bold" in c.get("fontname", "").lower() for c in chars) >= 0.8 * len(chars)
        top, bottom = float(raw["top"]), float(raw["bottom"])
        in_margin = top < _MARGIN_FRACTION * height or bottom > (1 - _MARGIN_FRACTION) * height
        lines.append(
            _Line(text, top, bottom, float(size), bold, in_margin, None, float(raw["x0"]), float(raw["x1"]))
        )
    for bbox, rows in tables:
        lines.append(_Line("\n".join(rows), bbox[1], bbox[3], 0.0, False, False, rows))
    lines.sort(key=lambda l: l.top)
    return _PageResult(lines, chars_raw, unmapped, found, fallbacks)


def _strip_margins(pages: list[list[_Line]], rep: _Report) -> int:
    """Remove running headers/footers and page numbers.

    A line is removed only if ALL of these hold:
      * it is one of the first 3 or last 3 lines of its page and sits in the page margin,
      * it is shorter than 80 characters,
      * it has no requirement ID and no modal verb (shall, must, should, will ...),
      * it is a page number, or (digits ignored) it repeats on at least 60% of pages.
    Every removed line is recorded in the report.
    """

    def candidates(lines: list[_Line]) -> list[int]:
        text_idx = [i for i, l in enumerate(lines) if l.table_rows is None]
        idx = sorted(set(text_idx[:3] + text_idx[-3:]))
        return [
            i
            for i in idx
            if lines[i].margin and len(lines[i].text) < 80 and not _CONTENT_SIGNAL_RE.search(lines[i].text)
        ]

    n = len(pages)
    seen: Counter = Counter()
    for lines in pages:
        seen.update({_norm_for_repeat(lines[i].text) for i in candidates(lines)})
    need = max(2, -(-n * 6 // 10)) if n >= 2 else n + 1  # ceil(0.6 * n)
    repeated = {k for k, v in seen.items() if k and v >= need}

    removed = 0
    for p, lines in enumerate(pages):
        drop: set[int] = set()
        for i in candidates(lines):
            t = lines[i].text
            if _PAGE_NUM_RE.match(t):
                rep.remove(t, "page_number", key="#")
                drop.add(i)
            elif _norm_for_repeat(t) in repeated:
                rep.remove(t, "repeated_header_footer")
                drop.add(i)
        if drop:
            removed += len(drop)
            pages[p] = [l for i, l in enumerate(lines) if i not in drop]
    return removed


_DANGLING_WORD_RE = re.compile(
    r"\b(?:of|and|or|the|a|an|to|for|in|on|with|by|at|from|as|per)$", re.I
)


def _pdf_is_heading(ln: _Line, body_size: float, body_bold: bool) -> bool:
    t = ln.text
    if ln.table_rows is not None or len(t) > 120 or _is_structural(t):
        return False
    if _LIST_RE.match(t) and not _NUMBERED_RE.match(t):
        return False  # a bullet; "1. Introduction" may still be a heading
    if body_size and ln.size >= body_size * 1.15:
        return True
    if not (ln.bold and not body_bold and len(t) <= 80):
        return False
    if _NUMBERED_RE.match(t) or _APPENDIX_RE.match(t):
        return True
    # Bold lines with digits that are not section numbers are content
    # (e.g. a name followed by an ID number on a cover page). A bold fragment
    # ending in "of", "and", "the" ... is an unfinished label (e.g. a table
    # cell "Rank of"), not a heading.
    return (
        not re.search(r"\d", t)
        and t[-1] not in ".,;"
        and not _DANGLING_WORD_RE.search(t)
    )


def _pdf_blocks(
    pages: list[list[_Line]], body_size: float, body_bold: bool, left: float = 0.0, right: float = 0.0
) -> list[Block]:
    """Group lines into blocks across the whole document (blocks may cross pages).

    `left`/`right` are the usual text margins. A line that ends before 75% of
    the text width was not wrapped, so the line break after it is kept.
    """
    out: list[Block] = []
    short_limit = left + 0.75 * (right - left) if right > left else 0.0
    cur: Optional[dict] = None  # {kind, lines, page, level, size}
    prev: Optional[_Line] = None

    def flush() -> None:
        nonlocal cur
        if cur:
            hard = cur["hard"] if cur["kind"] != "heading" else None
            text = _join_block_lines(cur["lines"], hard)
            out.append(Block(text, cur["kind"], cur["page"], cur["level"]))
            cur = None

    def new(kind: str, ln: _Line, page_no: int, level: Optional[int] = None) -> None:
        nonlocal cur
        flush()
        cur = {"kind": kind, "lines": [ln.text], "hard": [False], "page": page_no, "level": level,
               "size": ln.size, "last": ln}

    def append(ln: _Line) -> None:
        cur["hard"].append(short_limit > 0 and cur["last"].x1 < short_limit)
        cur["lines"].append(ln.text)
        cur["last"] = ln

    def continues_across_page(t: str) -> bool:
        if cur is None or cur["kind"] not in ("paragraph", "list"):
            return False
        last = cur["lines"][-1]
        if t[:1].islower():
            return True
        if _FIELD_RE.match(t) or (_GHERKIN_KW_RE.match(t) and cur["kind"] == "paragraph"):
            return cur["kind"] == "paragraph"
        return cur["kind"] == "paragraph" and last[-1:] not in ".!?:;"

    for page_no, lines in enumerate(pages, start=1):
        for idx, ln in enumerate(lines):
            new_page = idx == 0
            if ln.table_rows is not None:
                flush()
                out.append(Block(ln.text, "table", page_no))
                prev = None
                continue
            t = ln.text
            height = max(ln.bottom - ln.top, 1.0)
            big_gap = (
                prev is not None and not new_page and (ln.top - prev.bottom) > 0.6 * height
            )
            if _pdf_is_heading(ln, body_size, body_bold):
                big = body_size and ln.size >= body_size * 1.15
                if (
                    cur and cur["kind"] == "heading" and not big_gap and not new_page
                    and abs(ln.size - cur["size"]) < 0.5
                ):
                    append(ln)  # wrapped heading
                else:
                    level = _heading_level(t) or (1 if big else None)
                    new("heading", ln, page_no, level)
            elif _LIST_RE.match(t):
                new("list", ln, page_no)
            elif _starts_requirement(t):
                joinable = (
                    (_TAG_LINE_RE.match(t) or _FEATURE_LINE_RE.match(t))
                    and cur is not None and cur["kind"] == "paragraph"
                    and _ID_LINE_RE.match(cur["lines"][0])
                    and len(cur["lines"]) <= 2
                )
                if joinable:
                    append(ln)
                else:
                    new("paragraph", ln, page_no)
            elif cur is None or cur["kind"] == "heading":
                new("paragraph", ln, page_no)
            elif cur["kind"] == "list" and _FIELD_RE.match(t):
                new("paragraph", ln, page_no)
            elif new_page:
                if continues_across_page(t):
                    append(ln)
                else:
                    new("paragraph", ln, page_no)
            elif big_gap:
                new("paragraph", ln, page_no)
            else:
                append(ln)  # continuation of paragraph or list item
            prev = ln
    flush()
    return out


def _extract_pdf(data: bytes, cleaner: _Cleaner, warnings: list[str], rep: _Report):
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
    except Exception as exc:
        raise InvalidFileError("could not read PDF file") from exc
    if encrypted:
        raise EncryptedFileError("password-protected PDFs are not supported")

    pages: list[list[_Line]] = []
    raw_counts: list[int] = []
    failed: list[int] = []
    has_tables = False
    fallbacks = 0
    unmapped = 0
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise FileTooLargeError(f"PDF has more than {MAX_PDF_PAGES} pages")
            for page_no, page in enumerate(pdf.pages, start=1):
                try:
                    res = _pdf_page_lines(page, page_no, cleaner, rep)
                except Exception:
                    failed.append(page_no)
                    pages.append([])
                    raw_counts.append(0)
                    continue
                pages.append(res.lines)
                raw_counts.append(res.chars_raw)
                unmapped += res.unmapped
                has_tables = has_tables or res.tables_found
                fallbacks += res.table_fallbacks
    except IntakeError:
        raise
    except Exception as exc:
        raise InvalidFileError("could not read PDF file") from exc
    if pages and len(failed) == len(pages):
        raise InvalidFileError("could not read PDF file")

    page_count = len(pages)
    rep.pages_total = page_count
    rep.chars_raw = sum(raw_counts)
    if failed:
        warnings.append(
            "pages that could not be read (their text is missing): " + ", ".join(map(str, failed))
        )
    removed = _strip_margins(pages, rep)
    for i, lines in enumerate(pages, start=1):
        rep.per_page.append([i, raw_counts[i - 1], sum(_count_chars(l.text) for l in lines)])
    if removed:
        warnings.append(
            f"removed {removed} repeated header/footer lines (including page numbers); see extraction_report"
        )
    if unmapped:
        warnings.append(
            f"{unmapped} characters could not be mapped to text (PDF font encoding); some text may be missing"
        )
    if has_tables:
        warnings.append(
            "tables in PDFs were extracted row by row with ' | ' between cells; check complex tables"
        )
    if fallbacks:
        warnings.append(
            f"{fallbacks} table(s) in the PDF could not be extracted cleanly and were kept as plain text lines"
        )

    if not any(pages):
        return [], page_count, has_tables

    weight: Counter = Counter()
    bold_weight = total = 0
    for lines in pages:
        for l in lines:
            if l.table_rows is not None:
                continue
            weight[round(l.size, 1)] += len(l.text)
            total += len(l.text)
            if l.bold:
                bold_weight += len(l.text)
    body_size = weight.most_common(1)[0][0] if weight else 0.0
    body_bold = total > 0 and bold_weight / total > 0.5
    x0s = sorted(l.x0 for lines in pages for l in lines if l.table_rows is None)
    x1s = sorted(l.x1 for lines in pages for l in lines if l.table_rows is None)
    left = x0s[len(x0s) // 10] if x0s else 0.0  # 10th percentile
    right = x1s[(len(x1s) * 9) // 10] if x1s else 0.0  # 90th percentile
    return _pdf_blocks(pages, body_size, body_bold, left, right), page_count, has_tables


# --------------------------------------------------------------------------
# Assemble raw_text and chunk it
# --------------------------------------------------------------------------
_SENT_BOUNDARY = re.compile(r"(?<=[.!?۔؟。])[ ]+|\n+")
_LINE_BOUNDARY = re.compile(r"\n+")


@dataclass
class _Cand:
    start: int
    end: int
    kind: str
    path: tuple
    defines: Optional[str] = None
    req: bool = False
    group: Optional[int] = None  # index of the requirement group this piece belongs to


def _assemble(blocks: list[Block]) -> tuple[str, list[tuple[int, int]]]:
    parts: list[str] = []
    spans: list[tuple[int, int]] = []
    pos = 0
    for i, b in enumerate(blocks):
        if i > 0:
            sep = "\n" if (blocks[i - 1].kind == "list" and b.kind == "list") else "\n\n"
            parts.append(sep)
            pos += len(sep)
        parts.append(b.text)
        spans.append((pos, pos + len(b.text)))
        pos += len(b.text)
    return "".join(parts), spans


def _units(raw: str, start: int, end: int, boundary: re.Pattern) -> list[tuple[int, int]]:
    units: list[tuple[int, int]] = []
    s = start
    for m in boundary.finditer(raw, start, end):
        if m.start() > s:
            units.append((s, m.start()))
        s = m.end()
    if s < end:
        units.append((s, end))
    return units


def _word_split(raw: str, s: int, e: int, max_len: int) -> list[tuple[int, int]]:
    """Split one long unit at spaces. Never cuts inside a word."""
    out: list[tuple[int, int]] = []
    while e - s > max_len:
        cut = raw.rfind(" ", s + 1, s + max_len + 1)
        if cut == -1:  # one huge word: cut at the first space after the limit
            cut = raw.find(" ", s + max_len, e)
            if cut == -1:
                break
        out.append((s, cut))
        s = cut + 1
        while s < e and raw[s] == " ":
            s += 1
    out.append((s, e))
    return out


def _pack(units: list[tuple[int, int]], max_len: int) -> list[tuple[int, int]]:
    packed: list[tuple[int, int]] = []
    cs = ce = None
    for s, e in units:
        if cs is None:
            cs, ce = s, e
        elif e - cs <= max_len:
            ce = e
        else:
            packed.append((cs, ce))
            cs, ce = s, e
    if cs is not None:
        packed.append((cs, ce))
    return packed


def _split_span(raw: str, s: int, e: int, max_len: int, boundary: re.Pattern) -> list[tuple[int, int]]:
    """Units no longer than max_len: split at `boundary`, then at sentences, then at spaces."""
    out: list[tuple[int, int]] = []
    for us, ue in _units(raw, s, e, boundary):
        if ue - us <= max_len:
            out.append((us, ue))
        elif boundary is _SENT_BOUNDARY:
            out.extend(_word_split(raw, us, ue, max_len))
        else:
            for vs, ve in _units(raw, us, ue, _SENT_BOUNDARY):
                out.extend(_word_split(raw, vs, ve, max_len) if ve - vs > max_len else [(vs, ve)])
    return out


def _requirement_groups(blocks: list[Block]) -> dict[int, tuple[int, Optional[str]]]:
    """Find requirement blocks: start index -> (last index, defined ID or None).

    A group starts at a block whose first line is "ID: FR6", "FR6: ...", "TAG: ..."
    or "Feature: ...". It keeps the following paragraph/list blocks (e.g. its
    Scenarios, bullet lists, a DESC continued on the next page) until a heading,
    a table, the next requirement start, or (once a DEP: line has been seen, or
    for a one-line "FR6: ..." requirement) the first block that is not a field.
    """
    groups: dict[int, tuple[int, Optional[str]]] = {}
    n = len(blocks)
    i = 0
    while i < n:
        b = blocks[i]
        first = b.text.split("\n", 1)[0]
        if b.kind not in ("paragraph", "list") or not _starts_requirement(first):
            i += 1
            continue
        m = _ID_LINE_RE.match(first)
        inline = None if m else _INLINE_ID_RE.match(first)
        ref = m.group(1) if m else (inline.group(1) if inline else None)
        text_lines = b.text.split("\n")
        has_tag = any(_TAG_LINE_RE.match(l) for l in text_lines)
        has_feature = any(_FEATURE_LINE_RE.match(l) for l in text_lines)
        closed = bool(inline) or any(_DEP_LINE_RE.match(l) for l in text_lines)
        j = i
        while j + 1 < n:
            nb = blocks[j + 1]
            nfirst = nb.text.split("\n", 1)[0]
            if nb.kind not in ("paragraph", "list"):
                break
            if _ID_LINE_RE.match(nfirst) or _INLINE_ID_RE.match(nfirst):
                break
            if _TAG_LINE_RE.match(nfirst) and (has_tag or ref is None):
                break
            if _FEATURE_LINE_RE.match(nfirst) and (has_feature or ref is None):
                break
            if closed and not (_FIELD_RE.match(nfirst) or nfirst[:1].islower()):
                break
            j += 1
            nlines = nb.text.split("\n")
            has_tag = has_tag or any(_TAG_LINE_RE.match(l) for l in nlines)
            has_feature = has_feature or any(_FEATURE_LINE_RE.match(l) for l in nlines)
            closed = closed or any(_DEP_LINE_RE.match(l) for l in nlines)
        groups[i] = (j, ref)
        i = j + 1
    return groups


def _merge_short(cands: list[_Cand]) -> list[_Cand]:
    def mergeable(a: _Cand, b: _Cand) -> bool:
        return (
            a.kind == b.kind == "paragraph"
            and not a.req
            and not b.req
            and a.path == b.path
            and b.end - a.start <= MAX_CHUNK_CHARS
        )

    forward: list[_Cand] = []
    i = 0
    while i < len(cands):
        c = cands[i]
        while (
            c.kind == "paragraph"
            and c.end - c.start < MIN_CHUNK_CHARS
            and i + 1 < len(cands)
            and mergeable(c, cands[i + 1])
        ):
            c = _Cand(c.start, cands[i + 1].end, "paragraph", c.path)
            i += 1
        forward.append(c)
        i += 1

    result: list[_Cand] = []
    for c in forward:
        if (
            result
            and c.kind == "paragraph"
            and c.end - c.start < MIN_CHUNK_CHARS
            and mergeable(result[-1], c)
        ):
            p = result[-1]
            result[-1] = _Cand(p.start, c.end, "paragraph", p.path)
        else:
            result.append(c)
    return result


def _candidates(blocks: list[Block], raw: str, spans: list[tuple[int, int]]) -> tuple[list[_Cand], list[str]]:
    groups = _requirement_groups(blocks)
    cands: list[_Cand] = []
    headings: list[str] = []
    stack: list[tuple[int, str, bool]] = []  # (level, text, level_was_guessed)
    i = 0
    while i < len(blocks):
        b = blocks[i]
        s, e = spans[i]
        if b.kind == "heading":
            text = _heading_text(b.text)
            guessed = b.level is None
            if not guessed:
                level = b.level
            elif not stack:
                level = 1
            elif stack[-1][2]:
                level = stack[-1][0]  # sibling of the previous unnumbered heading
            else:
                level = stack[-1][0] + 1  # child of the numbered section
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, text, guessed))
            headings.append(text)
            cands.append(_Cand(s, e, "heading", tuple(t for _, t, _ in stack)))
            i += 1
            continue
        path = tuple(t for _, t, _ in stack)
        if i in groups:
            j, ref = groups[i]
            gs, ge = s, spans[j][1]
            if ge - gs <= HARD_MAX_CHUNK_CHARS:
                pieces = [(gs, ge)]
            else:
                units: list[tuple[int, int]] = []
                for k in range(i, j + 1):
                    units.extend(_split_span(raw, *spans[k], MAX_CHUNK_CHARS, _LINE_BOUNDARY))
                pieces = _pack(units, MAX_CHUNK_CHARS)
            for ps, pe in pieces:
                cands.append(_Cand(ps, pe, "paragraph", path, ref, True, i))
            i = j + 1
        elif b.kind == "list":
            j = i
            units = []
            while j < len(blocks) and blocks[j].kind == "list" and (j == i or j not in groups):
                ls, le = spans[j]
                units.extend(_split_span(raw, ls, le, MAX_CHUNK_CHARS, _SENT_BOUNDARY) if le - ls > MAX_CHUNK_CHARS else [(ls, le)])
                j += 1
            for cs, ce in _pack(units, MAX_CHUNK_CHARS):
                cands.append(_Cand(cs, ce, "list", path))
            i = j
        elif b.kind == "table":
            # One row per line; a chunk never ends inside a row.
            units = []
            for rs, re_ in _units(raw, s, e, _LINE_BOUNDARY):
                units.extend(_word_split(raw, rs, re_, HARD_MAX_CHUNK_CHARS) if re_ - rs > HARD_MAX_CHUNK_CHARS else [(rs, re_)])
            for cs, ce in _pack(units, MAX_CHUNK_CHARS):
                cands.append(_Cand(cs, ce, "table", path))
            i += 1
        else:  # paragraph
            units = _split_span(raw, s, e, MAX_CHUNK_CHARS, _SENT_BOUNDARY) if e - s > MAX_CHUNK_CHARS else [(s, e)]
            for cs, ce in _pack(units, MAX_CHUNK_CHARS):
                cands.append(_Cand(cs, ce, "paragraph", path))
            i += 1
    return _merge_short(cands), headings


def _is_toc_text(text: str) -> bool:
    lines = [l for l in text.split("\n") if l.strip()]
    return bool(lines) and sum(1 for l in lines if _TOC_LINE_RE.search(l)) / len(lines) >= 0.5


def _roles(cands: list[_Cand], raw: str, pages: list[Optional[int]]) -> list[str]:
    roles: list[str] = []
    for c in cands:
        text = raw[c.start : c.end]
        if any(_TOC_HEADING_RE.match(p) for p in c.path) or _is_toc_text(text):
            roles.append("toc")
        elif any(_APPENDIX_RE.match(p) for p in c.path):
            roles.append("appendix")
        else:
            roles.append("body")

    # Front matter: everything before the first "real" section heading
    # (e.g. "1. Introduction"), but only when the document clearly has front
    # matter: a table of contents, or a body that starts on a later page.
    start = next(
        (
            k
            for k, c in enumerate(cands)
            if c.kind == "heading" and roles[k] == "body" and _BODY_START_RE.match(c.path[-1])
        ),
        None,
    )
    if start:
        before = [k for k in range(start) if roles[k] == "body"]
        later_page = pages[start] is not None and all(
            pages[k] is not None and pages[k] < pages[start] for k in before
        )
        if "toc" in roles[:start] or later_page:
            for k in before:
                roles[k] = "front_matter"
    return roles


# --------------------------------------------------------------------------
# Requirement IDs, personal data, document style
# --------------------------------------------------------------------------
def _find_refs(text: str, prefixes: set[str]) -> list[str]:
    out: list[str] = []
    for m in _REF_RE.finditer(text):
        if m.group(1) in prefixes and m.group(0) not in out:
            out.append(m.group(0))
    return out


_PNR_RE = re.compile(r"(?<![\w-])(?:19|20)?(\d{2})(\d{2})(\d{2})[-+](\d{4})(?![\w-])")
_CNIC_RE = re.compile(r"(?<![\w-])\d{5}-\d{7}-\d(?![\w-])")
_SSN_RE = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{1,4}\)[\s.-]?)?\d{2,5}(?:[\s.-]\d{2,5}){1,4}(?!\w)"
)
_PHONE_KEYWORD_RE = re.compile(r"(?:phone|tel|telephone|mobile|cell|fax|call|contact|whatsapp)\b[^\n]{0,20}$", re.I)


def _find_pii(raw: str) -> dict[str, list[tuple[int, int]]]:
    """Spans of likely personal data. Only counts are ever reported, never values."""
    ids: list[tuple[int, int]] = []
    for m in _PNR_RE.finditer(raw):
        month, day = int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and (1 <= day <= 31 or 61 <= day <= 91):
            ids.append(m.span())
    ids += [m.span() for m in _CNIC_RE.finditer(raw)]
    ids += [m.span() for m in _SSN_RE.finditer(raw)]
    emails = [m.span() for m in _EMAIL_RE.finditer(raw)]
    taken = ids + emails
    phones: list[tuple[int, int]] = []
    for m in _PHONE_RE.finditer(raw):
        s, e = m.span()
        if any(s < te and ts < e for ts, te in taken):
            continue
        digits = sum(ch.isdigit() for ch in m.group(0))
        if not 9 <= digits <= 15:
            continue
        g = m.group(0)
        if (
            g.startswith(("+", "("))
            or _PHONE_KEYWORD_RE.search(raw[max(0, s - 40) : s])
            or re.fullmatch(r"0\d{2,4}[\s-]\d{6,8}|\d{3}[.-]\d{3}[.-]\d{4}", g)
        ):
            phones.append((s, e))
    return {"ID number": ids, "email address": emails, "phone number": phones}


_PII_PLACEHOLDER = {"ID number": "[ID NUMBER]", "email address": "[EMAIL]", "phone number": "[PHONE]"}
_PII_PLACEHOLDER_RE = re.compile(r"\[(?:ID NUMBER|EMAIL|PHONE)\]")


def _redact(text: str) -> tuple[str, Counter]:
    """Replace personal data with placeholders. Returns (text, count per kind)."""
    found = _find_pii(text)
    counts: Counter = Counter({k: len(v) for k, v in found.items() if v})
    if not counts:
        return text, counts
    spans = sorted((s, e, _PII_PLACEHOLDER[k]) for k, v in found.items() for s, e in v)
    out, pos = [], 0
    for s, e, ph in spans:
        if s < pos:  # overlapping match: already replaced
            continue
        out.append(text[pos:s])
        out.append(ph)
        pos = e
    out.append(text[pos:])
    return "".join(out), counts


_USER_STORY_RE = re.compile(r"\bAs an?\s+[^\n,]{1,80}?,?\s+I\s+(?:want|would like|need|can|should)\b", re.I)
_SCENARIO_RE = re.compile(r"^Scenario(?:\s+Outline)?\s*:", re.M)


def _document_style(raw: str, defined: Counter, headings: list[str]) -> str:
    if not raw.strip():
        return "unknown"
    if len(defined) >= 3:
        return "structured_srs"
    if len(_USER_STORY_RE.findall(raw)) + len(_SCENARIO_RE.findall(raw)) >= 2:
        return "user_stories"
    numbered = sum(1 for h in headings if _NUMBERED_RE.match(h))
    if numbered >= 3 and len(re.findall(r"\bshall\b", raw, re.I)) >= 3:
        return "structured_srs"
    return "informal_brief"


def _detect(headings: list[str], has_tables: bool, raw: str, defined: Counter, id_scheme: list[str], refs_total: int) -> Detected:
    def any_match(pattern: str) -> bool:
        return any(re.search(pattern, h, re.I) for h in headings)

    style = _document_style(raw, defined, headings)
    return Detected(
        has_glossary=any_match(r"glossary|definitions?|terminology"),
        has_vision_section=any_match(
            r"vision|overview|introduction|purpose|scope|background|goals?|objectives?"
        ),
        has_use_cases=any_match(r"use[\s-]?cases?|user stor(?:y|ies)|scenarios?")
        or bool(_SCENARIO_RE.search(raw) or _USER_STORY_RE.search(raw)),
        has_tables=has_tables,
        headings=headings,
        has_requirement_ids=bool(defined) or refs_total >= 3,
        id_scheme=id_scheme,
        document_style=style,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def _build(blocks: list[Block], warnings: list[str]):
    """Assemble raw_text, chunk it and fill the structure fields."""
    raw, spans = _assemble(blocks)
    cands, headings = _candidates(blocks, raw, spans)

    starts = [s for s, _ in spans]

    def page_at(pos: int) -> Optional[int]:
        k = bisect_right(starts, pos) - 1
        return blocks[k].page if k >= 0 else None

    pages = [page_at(c.start) for c in cands]
    roles = _roles(cands, raw, pages)
    # Only the body defines requirements. "FR26 - Log-in" in a release-plan
    # appendix or a contents page refers to FR26; it does not define it.
    for c, role in zip(cands, roles):
        if role != "body":
            c.defines = None

    defined: Counter = Counter()
    # Count each requirement group once (a long group may span several chunks).
    for g, d in {c.group: c.defines for c in cands if c.req and c.defines}.items():
        defined[d] += 1

    def_prefixes = {re.match(r"[A-Z]+", d).group(0) for d in defined}
    prefixes = _KNOWN_PREFIXES | def_prefixes
    all_refs = _find_refs(raw, prefixes)
    prefix_count: Counter = Counter(re.match(r"[A-Z]+", d).group(0) for d in (defined.elements() if defined else all_refs))
    id_scheme = [p for p, _ in prefix_count.most_common()]

    chunks: list[Chunk] = []
    for n, (c, page, role) in enumerate(zip(cands, pages, roles), start=1):
        text = raw[c.start : c.end]
        refs = [r for r in _find_refs(text, prefixes) if r != c.defines]
        chunks.append(
            Chunk(
                chunk_id=f"c{n:03d}",
                text=text,
                start_char=c.start,
                end_char=c.end,
                page=page,
                section_heading=c.path[-1] if c.path else None,
                kind=c.kind,  # type: ignore[arg-type]
                section_path=list(c.path),
                section_role=role,  # type: ignore[arg-type]
                requirement_refs=refs,
                defines_ref=c.defines,
                contains_pii=bool(_PII_PLACEHOLDER_RE.search(text)),
            )
        )

    # --- checks that only produce warnings --------------------------------
    dups = [f"{d} (x{k})" for d, k in defined.items() if k > 1]
    if dups:
        warnings.append("duplicate requirement IDs: " + ", ".join(dups))
    if defined:
        undefined: list[str] = []
        for line in raw.split("\n"):
            if _DEP_LINE_RE.match(line):
                for r in _find_refs(line, prefixes):
                    if r not in defined and r not in undefined:
                        undefined.append(r)
        if undefined:
            warnings.append("DEP lines reference IDs that are not defined: " + ", ".join(undefined))

    return raw, chunks, headings, defined, id_scheme, len(all_refs)


def _coverage(rep: _Report, raw: str, warnings: list[str]) -> ExtractionReport:
    chars_final = _count_chars(raw)
    expected = rep.chars_raw - rep.removed_chars
    retention = round(chars_final / expected, 4) if expected > 0 else 1.0
    suspect = False
    pages_with_text = sum(1 for _, _, final in rep.per_page if final > 0)
    total = rep.pages_total
    if total:
        empty = [p for p, _, final in rep.per_page if final == 0]
        if pages_with_text == 0:
            warnings.append("no extractable text, possible scanned PDF")
            suspect = True
        else:
            if pages_with_text < _MIN_TEXT_PAGE_SHARE * total:
                warnings.append(
                    f"only {pages_with_text} of {total} pages have extractable text, possible scanned PDF"
                )
                suspect = True
            if empty:
                warnings.append(
                    "pages with no extractable text (possible scanned pages): " + ", ".join(map(str, empty))
                )
                if len(empty) > _MAX_EMPTY_PAGE_SHARE * total:
                    suspect = True
    if expected > 0 and retention < _MIN_RETENTION:
        warnings.append(
            f"only {retention:.0%} of the extracted text was kept; some text may be missing"
        )
        suspect = True
    return ExtractionReport(
        pages_total=total,
        pages_with_text=pages_with_text,
        chars_raw=rep.chars_raw,
        chars_final=chars_final,
        retention_ratio=retention,
        removed_lines=rep.removed_lines(),
        per_page=[PageStat(page=p, chars_raw=r, chars_final=f) for p, r, f in rep.per_page],
        suspect=suspect,
    )


def ingest(file_bytes: bytes, filename: str, source_type: str, uploaded_by: str) -> NormalizedDoc:
    """Turn uploaded bytes into a NormalizedDoc. Raises IntakeError subclasses."""
    name, uploaded_by, kind = _validate(file_bytes, filename, source_type, uploaded_by)
    data = bytes(file_bytes)
    sha256 = hashlib.sha256(data).hexdigest()

    cleaner = _Cleaner()
    warnings: list[str] = []
    rep = _Report()
    page_count: Optional[int] = None
    pdf_tables = False

    if kind == "pdf":
        blocks, page_count, pdf_tables = _extract_pdf(data, cleaner, warnings, rep)
    elif kind == "docx":
        blocks = _extract_docx(data, cleaner, warnings, rep)
        if not blocks:
            warnings.append("no extractable text")
    else:
        blocks = _extract_text(data, cleaner, warnings, rep)
        if not blocks:
            raise EmptyFileError("file contains no text")

    blocks = [b for b in blocks if b.text]
    # Personal data is hidden BEFORE raw_text is assembled, so offsets stay exact
    # and neither the UI nor the Summarizer's LLM ever receives the values.
    pii_counts: Counter = Counter()
    for b in blocks:
        hidden, found = _redact(b.text)
        if found:
            # Hidden characters count as intentionally removed, like header lines.
            rep.removed_chars += _count_chars(b.text) - _count_chars(hidden)
            b.text = hidden
            pii_counts.update(found)
    for kind, n in pii_counts.items():
        ph = _PII_PLACEHOLDER[kind]
        warnings.append(f"personal data hidden: {n} {kind}(s) replaced with {ph}")
        rep.removed[("personal_data", ph)] = [ph, n]  # only the placeholder, never the value
    raw_text, chunks, headings, defined, id_scheme, refs_total = _build(blocks, warnings)
    has_tables = pdf_tables or any(b.kind == "table" for b in blocks)

    if cleaner.removed:
        warnings.append(f"removed {cleaner.removed} invisible or control characters")
    if _has_injection(raw_text) and "possible prompt injection text detected" not in warnings:
        warnings.append("possible prompt injection text detected")
    report = _coverage(rep, raw_text, warnings)

    return NormalizedDoc(
        doc_id=str(uuid.uuid4()),
        filename=name,
        source_type=source_type,  # type: ignore[arg-type]
        uploaded_by=uploaded_by,
        sha256=sha256,
        uploaded_at=datetime.now(timezone.utc),
        page_count=page_count,
        raw_text=raw_text,
        chunks=chunks,
        detected=_detect(headings, has_tables, raw_text, defined, id_scheme, refs_total),
        warnings=warnings,
        extraction_report=report,
    )
