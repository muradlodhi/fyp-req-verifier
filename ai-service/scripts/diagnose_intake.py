"""Diagnose what Intake extracts from a local file (PDF, DOCX, TXT, MD).

Uses only the public ingest() and the NormalizedDoc it returns, so it keeps
working when Intake internals change. Prints counts and short previews only.
Run it on local files; never paste personal data from its output anywhere.

    python scripts/diagnose_intake.py path/to/file.pdf [--show FR6,QR1,c010]
"""
from __future__ import annotations

import argparse
import io
import statistics
import sys
from collections import Counter
from pathlib import Path

AI_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

from intake import ingest  # noqa: E402


def diagnose(path: Path, show: list[str]) -> None:
    doc = ingest(path.read_bytes(), path.name, "freelancer_srs", "diagnostic")
    rep = doc.extraction_report
    print(f"File: {path.name}  pages={doc.page_count}")
    print(f"raw_text: {len(doc.raw_text)} chars, {doc.raw_text.count(chr(10))} newlines, {len(doc.chunks)} chunks")

    if rep is not None:
        print(
            f"\nExtraction: pages_with_text={rep.pages_with_text}/{rep.pages_total} "
            f"chars_raw={rep.chars_raw} chars_final={rep.chars_final} "
            f"retention={rep.retention_ratio:.4f} suspect={rep.suspect}"
        )
        for r in rep.removed_lines:
            print(f"  removed x{r.count:<4} {r.reason:<24} e.g. {r.text[:60]!r}")
        if rep.per_page:
            print("\n page | chars_raw | chars_final")
            for p in rep.per_page:
                flag = "  <-- empty" if p.chars_final == 0 else ""
                print(f" {p.page:4d} | {p.chars_raw:9d} | {p.chars_final:11d}{flag}")

    if doc.chunks:
        lens = [len(c.text) for c in doc.chunks]
        print(
            f"\nChunks: min={min(lens)} median={statistics.median(lens)} max={max(lens)} "
            f"kinds={dict(Counter(c.kind for c in doc.chunks))} "
            f"roles={dict(Counter(c.section_role for c in doc.chunks))}"
        )
    defined = [c.defines_ref for c in doc.chunks if c.defines_ref]
    d = doc.detected
    print(
        f"Detected: style={d.document_style} id_scheme={d.id_scheme} "
        f"defined_ids={len(set(defined))} headings={len(d.headings)} tables={d.has_tables}"
    )
    print("\nWarnings:")
    for w in doc.warnings:
        print(f"  - {w}")

    for c in doc.chunks:
        if c.chunk_id in show or (c.defines_ref and c.defines_ref in show):
            print(
                f"\n----- {c.chunk_id} page={c.page} kind={c.kind} role={c.section_role} "
                f"defines={c.defines_ref} refs={c.requirement_refs} pii={c.contains_pii}"
            )
            print(f"path: {' > '.join(c.section_path)}")
            print(c.text)


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")  # Windows consoles
    parser = argparse.ArgumentParser(description="Diagnose Intake output for a local file.")
    parser.add_argument("path", type=Path, help="Path to a local PDF/DOCX/TXT/MD file")
    parser.add_argument("--show", default="", help="Comma-separated chunk ids or requirement ids to print")
    args = parser.parse_args()
    diagnose(args.path, [s.strip() for s in args.show.split(",") if s.strip()])
