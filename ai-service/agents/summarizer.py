"""Summarizer agent: NormalizedDoc -> RequirementList, in batches.

The document is not sent in one call (a 58-page SRS is ~40k tokens, more than a
free-tier request allows). Instead:

1. Only content chunks are used: no headings (their text is in section_path),
   no cover/front matter, no table of contents, and no appendix when the body
   defines requirement IDs (appendices then hold prioritisation tables etc.).
2. Chunks are packed in document order into batches of about BATCH_CHARS
   characters. A chunk is never split, so a requirement block stays whole.
3. Each batch is one run_llm("summarizer_v2") call. If the request is too large (HTTP 413)
   or the reply keeps failing JSON validation, the batch is split in half and retried.
4. Every requirement is grounded deterministically: its source_quote must
   appear in raw_text (whitespace differences tolerated), chunk_id is set to
   the chunk the quote really comes from, and source_ref to that chunk's own
   requirement ID (e.g. "FR6"). Ungrounded requirements are dropped and counted.
5. Requirements are de-duplicated, sorted by position and numbered REQ-001...
6. With several batches, one small run_llm("summarizer_merge_v1") call writes
   the overall summary; if it fails, the first batch summary is used.

Batches are sent SUMMARIZER_CONCURRENCY at a time (default 3). On a rate-limited
(free) plan llm.py pauses every thread together when the provider says to wait.
An optional `progress(stage, done, total)` callback reports how far it has got.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel, Field

from llm import PROMPTS_DIR, LLMError, LLMRequestTooLargeError, LLMValidationError, reasoning_effort, run_llm
from schemas import Chunk, NormalizedDoc, Requirement, RequirementList

log = logging.getLogger("summarizer")

BATCH_PROMPT = "summarizer_v2"
MERGE_PROMPT = "summarizer_merge_v1"
DEFAULT_BATCH_CHARS = 6000
DEFAULT_CONCURRENCY = 3
MAX_CONCURRENCY = 8

Progress = Callable[[str, int, int], None]  # (stage, done, total)
MAX_ASSUMPTIONS = 8


class DocSummary(BaseModel):
    summary: str
    assumptions: list[str] = Field(default_factory=list)


def _batch_chars() -> int:
    try:
        return max(100, int(os.getenv("SUMMARIZER_BATCH_CHARS", DEFAULT_BATCH_CHARS)))
    except ValueError:
        return DEFAULT_BATCH_CHARS


def _concurrency() -> int:
    try:
        return min(MAX_CONCURRENCY, max(1, int(os.getenv("SUMMARIZER_CONCURRENCY", DEFAULT_CONCURRENCY))))
    except ValueError:
        return DEFAULT_CONCURRENCY


def cache_key(doc: NormalizedDoc) -> Optional[str]:
    """Key under which a finished result for this document may be saved and reused.

    It covers everything that decides the result: the document text, the model and
    its reasoning effort, the batch size, both prompt files and this module's own
    code. Changing any of them means a fresh extraction. None when LLM_MODEL is not
    set or SUMMARIZER_CACHE=0.
    """
    if os.getenv("SUMMARIZER_CACHE", "1").strip().lower() in ("0", "off", "false", "no"):
        return None
    model = os.getenv("LLM_MODEL", "").strip()
    if not model:
        return None
    h = hashlib.sha256()
    for part in (
        "summary-cache-v1",
        model,
        str(reasoning_effort(model)),
        str(_batch_chars()),
        doc.source_type,
        doc.detected.document_style,
        doc.raw_text,
    ):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    for name in (BATCH_PROMPT, MERGE_PROMPT):
        h.update((PROMPTS_DIR / f"{name}.txt").read_bytes())
    h.update(Path(__file__).read_bytes())
    return h.hexdigest()


def _report(progress: Optional[Progress], stage: str, done: int, total: int) -> None:
    if progress is None:
        return
    try:
        progress(stage, done, total)
    except Exception as exc:  # progress display must never break extraction
        log.warning("progress callback failed (%s)", type(exc).__name__)


# --------------------------------------------------------------------------
# Quote grounding
# --------------------------------------------------------------------------
def _ground_quote(quote: str, raw_text: str) -> Optional[str]:
    """Return the exact raw_text passage that `quote` copies, or None.

    raw_text keeps line breaks from the document (e.g. before "DESC:" or each
    Given/When/Then step), and an LLM often writes a space there instead. So the
    match ignores differences in whitespace only; every other character must be
    identical. The returned passage is sliced from raw_text, so it is verbatim.
    """
    span = _find_quote(quote, raw_text)
    return raw_text[span[0] : span[1]] if span else None


def _find_quote(quote: str, text: str, start: int = 0, end: Optional[int] = None) -> Optional[tuple[int, int]]:
    """(start, end) of `quote` inside text[start:end], tolerating whitespace differences."""
    if not quote or not quote.strip():
        return None
    end = len(text) if end is None else end
    i = text.find(quote, start, end)
    if i != -1:
        return i, i + len(quote)
    pattern = re.compile(r"\s+".join(re.escape(w) for w in quote.split()))
    m = pattern.search(text, start, end)
    return m.span() if m else None


def _locate(req: Requirement, doc: NormalizedDoc, by_id: dict[str, Chunk], batch: list[Chunk]):
    """Find where the quote really is: the claimed chunk first, then the batch, then anywhere."""
    raw = doc.raw_text
    candidates: list[Chunk] = []
    if req.chunk_id in by_id:
        candidates.append(by_id[req.chunk_id])
    candidates += [c for c in batch if c.chunk_id != req.chunk_id]
    for c in candidates:
        span = _find_quote(req.source_quote, raw, c.start_char, c.end_char)
        if span:
            return span, c
    span = _find_quote(req.source_quote, raw)
    if span is None:
        return None, None
    owner = next((c for c in doc.chunks if c.start_char <= span[0] < c.end_char), None)
    return span, owner


# --------------------------------------------------------------------------
# Batching
# --------------------------------------------------------------------------
def _content_chunks(doc: NormalizedDoc) -> list[Chunk]:
    """Chunks the LLM should read.

    In a structured SRS (the body defines IDs such as FR6), requirements live in
    the top-level sections that contain those ID blocks (e.g. "3. Specific
    requirements"). Introduction and overview sections only describe the same
    features again in prose, so they are skipped to avoid duplicates.
    """
    skip = {"front_matter", "toc"}
    tops = {c.section_path[0] for c in doc.chunks if c.defines_ref and c.section_path}
    if any(c.defines_ref for c in doc.chunks):
        skip.add("appendix")
    out = [c for c in doc.chunks if c.kind != "heading" and c.section_role not in skip]
    if tops:
        out = [c for c in out if c.defines_ref or (c.section_path and c.section_path[0] in tops)]
    return out


def _intro_text(doc: NormalizedDoc, sent: list[Chunk], limit: int = 1500) -> str:
    """Opening body text that was not sent for extraction (context for the overall summary)."""
    sent_ids = {c.chunk_id for c in sent}
    parts: list[str] = []
    size = 0
    for c in doc.chunks:
        if c.kind == "heading" or c.section_role != "body" or c.chunk_id in sent_ids:
            continue
        parts.append(c.text)
        size += len(c.text)
        if size >= limit:
            break
    return "\n\n".join(parts)[:limit]


def _make_batches(chunks: list[Chunk], max_chars: int) -> list[list[Chunk]]:
    batches: list[list[Chunk]] = []
    cur: list[Chunk] = []
    size = 0
    for c in chunks:
        if cur and size + len(c.text) > max_chars:
            batches.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += len(c.text)
    if cur:
        batches.append(cur)
    return batches


def _batch_inputs(doc: NormalizedDoc, chunks: list[Chunk], label: str) -> dict:
    return {
        "doc_id": doc.doc_id,
        "filename": doc.filename,
        "source_type": doc.source_type,
        "document_style": doc.detected.document_style,
        "batch": label,
        "chunks": [
            {
                "chunk_id": c.chunk_id,
                "text": c.text,
                "section_path": c.section_path,
                "defines_ref": c.defines_ref,
                "requirement_refs": c.requirement_refs,
            }
            for c in chunks
        ],
    }


def _run_batch(doc: NormalizedDoc, chunks: list[Chunk], label: str) -> list[tuple[list[Chunk], RequirementList]]:
    """One LLM call. If the request is too large (HTTP 413) or the model keeps
    returning invalid JSON (usually a reply cut off because it was too long),
    split the batch in half and try each half (down to single chunks)."""
    try:
        return [(chunks, run_llm(BATCH_PROMPT, _batch_inputs(doc, chunks, label), RequirementList))]
    except (LLMRequestTooLargeError, LLMValidationError) as exc:
        if len(chunks) <= 1:
            raise
        mid = len(chunks) // 2
        log.info("summarizer batch %s failed (%s); splitting into 2", label, type(exc).__name__)
        return _run_batch(doc, chunks[:mid], label + "a") + _run_batch(doc, chunks[mid:], label + "b")


def _run_batches(
    doc: NormalizedDoc,
    batches: list[list[Chunk]],
    label_prefix: str,
    progress: Optional[Progress],
    stage: str,
) -> list[tuple[list[Chunk], RequirementList]]:
    """Run every batch, up to _concurrency() at a time. Results keep batch order."""
    total = len(batches)
    labels = [f"{label_prefix}{n}/{total}" for n in range(1, total + 1)]
    _report(progress, stage, 0, total)
    workers = min(_concurrency(), total)
    if workers <= 1:
        out: list[tuple[list[Chunk], RequirementList]] = []
        for i, chunks in enumerate(batches):
            out.extend(_run_batch(doc, chunks, labels[i]))
            _report(progress, stage, i + 1, total)
        return out

    per_batch: list[list[tuple[list[Chunk], RequirementList]]] = [[] for _ in batches]
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="summarizer")
    try:
        futures = {pool.submit(_run_batch, doc, chunks, labels[i]): i for i, chunks in enumerate(batches)}
        for done, fut in enumerate(as_completed(futures), start=1):
            per_batch[futures[fut]] = fut.result()  # re-raises the batch's error
            _report(progress, stage, done, total)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return [item for items in per_batch for item in items]


# --------------------------------------------------------------------------
# Modality: the source wording decides priority and strength, not the LLM
# --------------------------------------------------------------------------
_MUST_RE = re.compile(r"\b(?:shall|must|required|mandatory)\b|^MUST\s*:", re.I | re.M)
_SHOULD_RE = re.compile(r"\bshould\b|^PLAN\s*:", re.I | re.M)
_COULD_RE = re.compile(r"\b(?:may|could|optional(?:ly)?|nice to have)\b|^WISH\s*:", re.I | re.M)
_TEXT_MODAL_RE = {
    "must": (re.compile(r"\b(should|may|could)\b", re.I), "shall"),
    "should": (re.compile(r"\b(must|shall)\b", re.I), "should"),
    "could": (re.compile(r"\b(must|shall|should)\b", re.I), "may"),
}


def _source_strength(quote: str) -> Optional[str]:
    """'must' | 'should' | 'could' from the quote's own wording, or None if it has none.

    If several appear, the strongest wins (a quote saying "must ... should" is a must).
    """
    if _MUST_RE.search(quote):
        return "must"
    if _SHOULD_RE.search(quote):
        return "should"
    if _COULD_RE.search(quote):
        return "could"
    return None


_LEVEL_RE = {
    "must": re.compile(r"^MUST\s*:", re.M),
    "should": re.compile(r"^PLAN\s*:", re.M),
    "could": re.compile(r"^WISH\s*:", re.M),
}
_RANK = {"could": 1, "should": 2, "must": 3}


def _level_strength(block_text: str) -> Optional[str]:
    """Strength of a Planguage level line (MUST: / PLAN: / WISH:) in the requirement block."""
    for strength in ("must", "should", "could"):
        if _LEVEL_RE[strength].search(block_text):
            return strength
    return None


def _align_modality(req: Requirement, block_text: str = "") -> Requirement:
    """Make priority and the requirement text match the strength of the source.

    The LLM sometimes rewrites "should" as "must" (or the reverse). The verbatim quote
    decides, together with the block's Planguage level line: "MUST: 100% of the time"
    makes a quality requirement mandatory even if its SCALE line says "should". The
    strongest of the two wins. Priority is set from it, and any stronger/weaker modal
    verb in `text` is replaced. A "wont" priority (explicitly deferred) and sources
    with no modal verb are left as the LLM gave them.
    """
    found = [s for s in (_source_strength(req.source_quote), _level_strength(block_text)) if s]
    if not found or req.priority == "wont":
        return req
    strength = max(found, key=_RANK.__getitem__)
    pattern, word = _TEXT_MODAL_RE[strength]

    def keep_case(m: re.Match) -> str:
        return word.capitalize() if m.group(0)[:1].isupper() else word

    return req.model_copy(update={"priority": strength, "text": pattern.sub(keep_case, req.text)})


def _dedupe(items: list[str], limit: int) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for s in items:
        key = " ".join(s.lower().split())
        if key and key not in seen:
            seen.add(key)
            out.append(s.strip())
    return out[:limit]


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def _ground(
    doc: NormalizedDoc,
    results: list[tuple[list[Chunk], RequirementList]],
    by_id: dict[str, Chunk],
    seen: set[tuple[int, int]],
    located: list[tuple[int, Requirement]],
) -> int:
    """Ground every requirement in `results`; append to `located`. Returns the number dropped."""
    dropped = 0
    for chunks, result in results:
        for req in result.requirements:
            span, owner = _locate(req, doc, by_id, chunks)
            if span is None or owner is None or span in seen:  # ungrounded, or extracted twice
                dropped += 1
                continue
            seen.add(span)
            located.append(
                (
                    span[0],
                    req.model_copy(
                        update={
                            "source_quote": doc.raw_text[span[0] : span[1]],
                            "chunk_id": owner.chunk_id,
                            "source_ref": owner.defines_ref,
                        }
                    ),
                )
            )
    return dropped


def summarizer_node(doc: NormalizedDoc, progress: Optional[Progress] = None) -> RequirementList:
    """Extract structured requirements from a NormalizedDoc and ground source quotes."""
    started = time.monotonic()
    sent = _content_chunks(doc)
    batches = _make_batches(sent, _batch_chars())
    if not batches:
        log.info("summarizer_node: no content chunks (doc_id=%s)", doc.doc_id)
        return RequirementList(summary="The document contains no extractable text.", requirements=[])

    results = _run_batches(doc, batches, "", progress, "extracting")

    by_id = {c.chunk_id: c for c in doc.chunks}
    located: list[tuple[int, Requirement]] = []
    seen: set[tuple[int, int]] = set()
    dropped = _ground(doc, results, by_id, seen, located)

    # Coverage pass: every requirement block (FR6, QR9 ...) must yield a requirement.
    # Blocks the first pass missed are sent again on their own, in smaller batches.
    covered = {r.chunk_id for _, r in located}
    missing = [c for c in sent if c.defines_ref and c.chunk_id not in covered]
    retried = len(missing)
    if missing:
        log.info("summarizer coverage pass for %d requirement block(s) (doc_id=%s)", len(missing), doc.doc_id)
        small = _make_batches(missing, max(100, _batch_chars() // 2))
        extra = _run_batches(doc, small, "retry ", progress, "rechecking")
        dropped += _ground(doc, extra, by_id, seen, located)
        results.extend(extra)
    covered = {r.chunk_id for _, r in located}
    still_missing = [c.defines_ref for c in sent if c.defines_ref and c.chunk_id not in covered]

    located.sort(key=lambda t: t[0])
    requirements = [
        _align_modality(r, by_id[r.chunk_id].text if r.chunk_id in by_id else "").model_copy(
            update={"id": f"REQ-{i:03d}"}
        )
        for i, (_, r) in enumerate(located, start=1)
    ]
    log.info(
        "summarizer_node dropped %d ungrounded or duplicate requirement(s) "
        "(doc_id=%s kept=%d batches=%d retried_blocks=%d still_missing=%d)",
        dropped,
        doc.doc_id,
        len(requirements),
        len(batches),
        retried,
        len(still_missing),
    )

    summaries = [r.summary for _, r in results if r.summary.strip()]
    assumptions = _dedupe([a for _, r in results for a in r.assumptions], MAX_ASSUMPTIONS * 3)
    summary = summaries[0] if summaries else ""
    if len(results) > 1:
        _report(progress, "summarizing", 0, 1)
        try:
            merged = run_llm(
                MERGE_PROMPT,
                {
                    "filename": doc.filename,
                    "document_style": doc.detected.document_style,
                    "requirement_count": len(requirements),
                    "document_intro": _intro_text(doc, sent),
                    "batch_summaries": summaries,
                    "batch_assumptions": assumptions,
                },
                DocSummary,
            )
            summary, assumptions = merged.summary, merged.assumptions
        except LLMError as exc:
            log.warning("summary merge failed (%s); using the first batch summary", type(exc).__name__)

    log.info(
        "summarizer_node finished in %.1fs (doc_id=%s batches=%d concurrency=%d)",
        time.monotonic() - started,
        doc.doc_id,
        len(batches),
        _concurrency(),
    )
    return RequirementList(
        summary=summary,
        requirements=requirements,
        assumptions=_dedupe(assumptions, MAX_ASSUMPTIONS),
    )
