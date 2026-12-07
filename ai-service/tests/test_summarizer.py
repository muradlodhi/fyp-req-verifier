"""Unit tests for ai-service/agents/summarizer.py using a fake run_llm (no network)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

import agents.summarizer as summarizer
from intake import ingest
from llm import LLMOutputError, LLMRequestTooLargeError
from schemas import Chunk, Detected, NormalizedDoc, Requirement, RequirementList


def _make_doc(raw_text: str) -> NormalizedDoc:
    return NormalizedDoc(
        doc_id="doc-001",
        filename="brief.txt",
        source_type="client_brief",
        uploaded_by="murad",
        sha256="a" * 64,
        uploaded_at=datetime.now(timezone.utc),
        page_count=None,
        raw_text=raw_text,
        chunks=[
            Chunk(
                chunk_id="c001",
                text=raw_text,
                start_char=0,
                end_char=len(raw_text),
                kind="paragraph",
            )
        ]
        if raw_text
        else [],
        detected=Detected(),
        warnings=[],
    )


def _req(req_id: str, quote: str, chunk_id: str = "c001") -> Requirement:
    return Requirement(
        id=req_id,
        source_quote=quote,
        chunk_id=chunk_id,
        text=f"Requirement for {req_id}",
        type="functional",
        priority="must",
        ambiguities=[],
        clarifying_questions=[],
        assumptions=[],
        verification_method="test",
        status="draft",
        version=1,
    )


def test_summarizer_keeps_only_verbatim_quotes_and_logs_drop_count(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    doc = _make_doc("Users must log in with email. Tasks must have a title.")

    captured: dict = {}

    def fake_run_llm(prompt_name: str, inputs: dict, schema, max_retries: int = 2):
        captured["prompt_name"] = prompt_name
        captured["inputs"] = inputs
        captured["schema"] = schema
        return RequirementList(
            summary="Two requirements extracted.",
            assumptions=["Users have email addresses."],
            requirements=[
                _req("REQ-001", "Users must log in with email."),
                _req("REQ-002", "Hallucinated quote not in document."),
                _req("REQ-003", ""),  # empty quote must also be dropped
                _req("REQ-004", "Tasks must have a title."),
            ],
        )

    monkeypatch.setattr(summarizer, "run_llm", fake_run_llm)

    with caplog.at_level(logging.INFO, logger="summarizer"):
        result = summarizer.summarizer_node(doc)

    assert captured["prompt_name"] == "summarizer_v2"
    assert captured["schema"] is RequirementList
    assert captured["inputs"]["chunks"][0]["text"] == doc.raw_text
    assert "raw_text" not in captured["inputs"]  # the chunks carry the text; no duplicate copy
    # Kept requirements are renumbered in document order.
    assert [r.id for r in result.requirements] == ["REQ-001", "REQ-002"]
    assert [r.source_quote for r in result.requirements] == [
        "Users must log in with email.",
        "Tasks must have a title.",
    ]
    assert result.summary == "Two requirements extracted."
    assert result.assumptions == ["Users have email addresses."]
    assert any("dropped 2" in rec.getMessage() for rec in caplog.records)


def test_summarizer_logs_zero_when_all_quotes_match(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    doc = _make_doc("The API shall return JSON.")

    def fake_run_llm(prompt_name: str, inputs: dict, schema, max_retries: int = 2):
        return RequirementList(
            summary="API requirement.",
            assumptions=[],
            requirements=[_req("REQ-001", "The API shall return JSON.")],
        )

    monkeypatch.setattr(summarizer, "run_llm", fake_run_llm)

    with caplog.at_level(logging.INFO, logger="summarizer"):
        result = summarizer.summarizer_node(doc)

    assert len(result.requirements) == 1
    assert any("dropped 0" in rec.getMessage() for rec in caplog.records)


def test_summarizer_accepts_quote_that_differs_only_in_whitespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Intake keeps line breaks (e.g. before DESC:); the LLM may write a space there."""
    doc = _make_doc("ID: FR6\nTITLE: Search\nDESC: A user should be able\nto search.")

    def fake_run_llm(prompt_name: str, inputs: dict, schema, max_retries: int = 2):
        return RequirementList(
            summary="One requirement.",
            assumptions=[],
            requirements=[
                _req("REQ-001", "TITLE: Search DESC: A user  should be able to search."),
                _req("REQ-002", "TITLE: Search DESC: A user could be able"),  # word differs
            ],
        )

    monkeypatch.setattr(summarizer, "run_llm", fake_run_llm)
    result = summarizer.summarizer_node(doc)

    assert [r.id for r in result.requirements] == ["REQ-001"]
    # The stored quote is the exact passage from raw_text, line breaks included.
    assert result.requirements[0].source_quote == "TITLE: Search\nDESC: A user should be able\nto search."
    assert result.requirements[0].source_quote in doc.raw_text


# --------------------------------------------------------------------------
# Batching on a real Intake document
# --------------------------------------------------------------------------
SRS = """Lunch Finder SRS

Table of Contents

1. Introduction ............ 1
2. Requirements ............ 2

1. Introduction

Lunch Finder helps office workers find lunch. Contact [EMAIL] for questions.

2. Requirements

ID: FR1
TITLE: Register
DESC: A user should be able to register with an e-mail address.
DEP: none

ID: FR2
TITLE: Search
DESC: A user should be able to search for restaurants by price.
DEP: FR1

ID: QR1
TAG: ResponseTime
MUST: No more than 2 seconds 100% of the time

Appendix A: Release plan

FR1 and FR2 go into the first release.
"""


@pytest.fixture()
def srs_doc() -> NormalizedDoc:
    return ingest(SRS.encode(), "srs.txt", "freelancer_srs", "tester")


def _fake_by_quote(calls: list):
    """A fake LLM that returns one requirement per chunk, quoting its last line."""

    def fake(prompt_name: str, inputs: dict, schema, max_retries: int = 2):
        calls.append((prompt_name, inputs))
        if prompt_name == "summarizer_merge_v1":
            return schema(summary="Merged summary.", assumptions=["A1", "a1 ", "A2"])
        reqs = []
        for c in inputs["chunks"]:
            last = c["text"].split("\n")[-1]
            # Claim a WRONG chunk id on purpose: code must correct it.
            reqs.append(_req("REQ-001", last, chunk_id="c999"))
        return RequirementList(summary=f"Batch {inputs['batch']}.", assumptions=["A1"], requirements=reqs)

    return fake


def test_batches_skip_front_matter_toc_headings_and_appendix(srs_doc, monkeypatch):
    calls: list = []
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote(calls))
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    summarizer.summarizer_node(srs_doc)

    assert [p for p, _ in calls] == ["summarizer_v2"]
    sent = calls[0][1]["chunks"]
    texts = " ".join(c["text"] for c in sent)
    assert "Table of Contents" not in texts and "........" not in texts
    assert "first release" not in texts  # appendix skipped: the body defines IDs
    assert {c["defines_ref"] for c in sent} >= {"FR1", "FR2", "QR1"}
    fr2 = next(c for c in sent if c["defines_ref"] == "FR2")
    assert fr2["section_path"] == ["2. Requirements"] and fr2["requirement_refs"] == ["FR1"]


def test_small_batches_are_merged_numbered_and_grounded(srs_doc, monkeypatch):
    calls: list = []
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote(calls))
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "150")  # forces several batches
    result = summarizer.summarizer_node(srs_doc)

    batch_calls = [i for p, i in calls if p == "summarizer_v2"]
    assert len(batch_calls) >= 2
    labels = sorted((i["batch"] for i in batch_calls), key=lambda b: int(b.split("/")[0]))  # sent in parallel
    assert labels == [f"{n}/{len(batch_calls)}" for n in range(1, len(batch_calls) + 1)]
    assert calls[-1][0] == "summarizer_merge_v1"
    assert result.summary == "Merged summary."
    assert result.assumptions == ["A1", "A2"]  # de-duplicated

    ids = [r.id for r in result.requirements]
    assert ids == [f"REQ-{i:03d}" for i in range(1, len(ids) + 1)]
    by_ref = {r.source_ref: r for r in result.requirements if r.source_ref}
    assert set(by_ref) == {"FR1", "FR2", "QR1"}
    fr2_chunk = next(c for c in srs_doc.chunks if c.defines_ref == "FR2")
    assert by_ref["FR2"].chunk_id == fr2_chunk.chunk_id  # wrong chunk id corrected
    assert by_ref["FR2"].source_quote == "DEP: FR1"
    for r in result.requirements:
        assert r.source_quote in srs_doc.raw_text


def test_quote_found_in_toc_and_body_is_attributed_to_the_body(monkeypatch):
    doc = ingest(SRS.encode(), "srs.txt", "freelancer_srs", "tester")

    def fake(prompt_name, inputs, schema, max_retries=2):
        return RequirementList(summary="s", requirements=[_req("REQ-001", "1. Introduction", "c999")])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    result = summarizer.summarizer_node(doc)
    # "1. Introduction" appears in the TOC line first; it is grounded somewhere real.
    assert len(result.requirements) == 1
    assert result.requirements[0].source_quote == "1. Introduction"


def test_duplicate_extractions_are_dropped(srs_doc, monkeypatch):
    def fake(prompt_name, inputs, schema, max_retries=2):
        q = "A user should be able to register with an e-mail address."
        return RequirementList(summary="s", requirements=[_req("REQ-001", q), _req("REQ-002", q)])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    result = summarizer.summarizer_node(srs_doc)
    assert len(result.requirements) == 1 and result.requirements[0].source_ref == "FR1"


def test_too_large_batch_is_split_in_half(srs_doc, monkeypatch):
    sizes: list[int] = []

    def fake(prompt_name, inputs, schema, max_retries=2):
        if prompt_name == "summarizer_merge_v1":
            return schema(summary="merged")
        n = len(inputs["chunks"])
        sizes.append(n)
        if n > 2:
            raise LLMRequestTooLargeError("413")
        return RequirementList(summary="s", requirements=[])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    summarizer.summarizer_node(srs_doc)
    # 3 chunks -> 413 -> halves of 1 and 2 (the coverage pass then repeats the same pattern).
    assert sizes[:3] == [3, 1, 2]


def test_failed_merge_falls_back_to_first_summary(srs_doc, monkeypatch):
    def fake(prompt_name, inputs, schema, max_retries=2):
        if prompt_name == "summarizer_merge_v1":
            raise LLMOutputError("bad json")
        return RequirementList(summary=f"Batch {inputs['batch']}.", requirements=[])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "150")
    result = summarizer.summarizer_node(srs_doc)
    assert result.summary.startswith("Batch 1/")


def test_batch_failure_propagates(srs_doc, monkeypatch):
    def fake(prompt_name, inputs, schema, max_retries=2):
        raise LLMOutputError("rate limit")

    monkeypatch.setattr(summarizer, "run_llm", fake)
    with pytest.raises(LLMOutputError):
        summarizer.summarizer_node(srs_doc)


def test_empty_document_makes_no_llm_call(monkeypatch):
    def fake(*a, **k):
        raise AssertionError("must not be called")

    monkeypatch.setattr(summarizer, "run_llm", fake)
    result = summarizer.summarizer_node(_make_doc(""))
    assert result.requirements == []


def test_batch_with_invalid_json_is_split_in_half(srs_doc, monkeypatch):
    from llm import LLMValidationError

    sizes: list[int] = []

    def fake(prompt_name, inputs, schema, max_retries=2):
        if prompt_name == "summarizer_merge_v1":
            return schema(summary="merged")
        n = len(inputs["chunks"])
        sizes.append(n)
        if n > 2:
            raise LLMValidationError("cut-off reply")
        return RequirementList(summary="s", requirements=[])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    summarizer.summarizer_node(srs_doc)
    assert sizes[0] > 2 and len(sizes) > 1


def test_structured_srs_sends_only_sections_that_define_ids(srs_doc, monkeypatch):
    calls: list = []
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote(calls))
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    summarizer.summarizer_node(srs_doc)
    texts = " ".join(c["text"] for _, i in calls if "chunks" in i for c in i["chunks"])
    assert "Lunch Finder helps office workers" not in texts  # 1. Introduction is context only


def test_coverage_pass_retries_missed_requirement_blocks(srs_doc, monkeypatch):
    calls: list = []

    def fake(prompt_name, inputs, schema, max_retries=2):
        calls.append(inputs)
        if prompt_name == "summarizer_merge_v1":
            assert "Lunch Finder helps office workers" in inputs["document_intro"]
            return schema(summary="merged")
        reqs = []
        for c in inputs["chunks"]:
            # First pass "forgets" FR2; the coverage pass returns it.
            if c["defines_ref"] == "FR2" and not inputs["batch"].startswith("retry"):
                continue
            reqs.append(_req("REQ-001", c["text"].split("\n")[0], c["chunk_id"]))
        return RequirementList(summary="s", requirements=reqs)

    monkeypatch.setattr(summarizer, "run_llm", fake)
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "100000")
    result = summarizer.summarizer_node(srs_doc)
    retry = [i for i in calls if str(i.get("batch", "")).startswith("retry")]
    assert len(retry) == 1 and [c["defines_ref"] for c in retry[0]["chunks"]] == ["FR2"]
    assert {r.source_ref for r in result.requirements} == {"FR1", "FR2", "QR1"}
    assert result.summary == "merged"


@pytest.mark.parametrize(
    "quote,llm_text,llm_priority,want_text,want_priority",
    [
        # The real case: the source says "should", the LLM wrote "must".
        (
            "A first-time user of the mobile application should see the log-in page.",
            "When the app is launched for the first time, it must display the login page.",
            "must",
            "When the app is launched for the first time, it should display the login page.",
            "should",
        ),
        ("The user must provide user-name.", "The system should require a user name.", "should",
         "The system shall require a user name.", "must"),
        ("The system shall log errors.", "Must log errors.", "should", "Must log errors.", "must"),
        ("Users may export a CSV file.", "Users shall be able to export CSV.", "must",
         "Users may be able to export CSV.", "could"),
        ("MUST: No more than 2 seconds 100% of the time.", "Searches shall finish within 2 s.", "should",
         "Searches shall finish within 2 s.", "must"),
        ("WISH: No more than 1 second.", "Searches should finish within 1 s.", "must",
         "Searches may finish within 1 s.", "could"),
        # No modal verb in the source: keep what the LLM decided.
        ("No more than 2 seconds 100% of the time.", "Searches shall take under 2 s.", "must",
         "Searches shall take under 2 s.", "must"),
        # Strongest wins when both appear.
        ("Users must log in and should see a welcome page.", "Users must log in.", "should",
         "Users must log in.", "must"),
    ],
)
def test_priority_and_wording_follow_the_source(quote, llm_text, llm_priority, want_text, want_priority):
    req = _req("REQ-001", quote).model_copy(update={"text": llm_text, "priority": llm_priority})
    out = summarizer._align_modality(req)
    assert out.text == want_text
    assert out.priority == want_priority


QR13_BLOCK = (
    "ID: QR13\n"
    "TAG: RestaurantOwnerLoginAccountSecurity\n"
    "GIST: Security of accounts.\n"
    "SCALE: If a restaurant owner tries to log in to the web portal with a non-existing account "
    "then the restaurant owner should not be logged in.\n"
    "METER: 1000 attempts to log-in with a non-existing user account during testing.\n"
    "MUST: 100% of the time."
)


def test_must_level_line_in_block_makes_requirement_mandatory():
    # The quote is the SCALE line ("should"), but the block's level is MUST: the real QR13 case.
    quote = "SCALE: If a restaurant owner tries to log in to the web portal with a non-existing account"
    req = _req("REQ-001", quote).model_copy(
        update={"text": "The system should deny log-in for non-existing owner accounts.", "priority": "should"}
    )
    out = summarizer._align_modality(req, QR13_BLOCK)
    assert out.priority == "must"
    assert out.text == "The system shall deny log-in for non-existing owner accounts."


def test_words_outside_level_lines_do_not_raise_strength():
    block = "ID: FR1\nTITLE: Search\nDESC: The user should be able to search.\nRAT: Users must find food."
    req = _req("REQ-001", "DESC: The user should be able to search.").model_copy(update={"priority": "must"})
    assert summarizer._align_modality(req, block).priority == "should"


def test_wont_priority_is_never_overridden():
    req = _req("REQ-001", "This must be done in release 3.").model_copy(update={"priority": "wont"})
    assert summarizer._align_modality(req).priority == "wont"


def test_alignment_is_applied_in_summarizer_node(monkeypatch):
    doc = _make_doc("A user should be able to search for a restaurant.")

    def fake(prompt_name, inputs, schema, max_retries=2):
        r = _req("REQ-001", "A user should be able to search for a restaurant.")
        r = r.model_copy(update={"text": "Users must be able to search.", "priority": "must"})
        return RequirementList(summary="s", requirements=[r])

    monkeypatch.setattr(summarizer, "run_llm", fake)
    out = summarizer.summarizer_node(doc).requirements[0]
    assert out.text == "Users should be able to search." and out.priority == "should"


# --------------------------------------------------------------------------
# Speed: parallel batches, progress, cache key
# --------------------------------------------------------------------------
def test_parallel_batches_give_the_same_result_as_sequential(srs_doc, monkeypatch):
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "150")
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote([]))
    monkeypatch.setenv("SUMMARIZER_CONCURRENCY", "1")
    sequential = summarizer.summarizer_node(srs_doc)
    monkeypatch.setenv("SUMMARIZER_CONCURRENCY", "4")
    parallel = summarizer.summarizer_node(srs_doc)
    assert parallel.model_dump() == sequential.model_dump()


def test_batches_really_run_at_the_same_time(srs_doc, monkeypatch):
    import threading
    import time

    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "150")
    monkeypatch.setenv("SUMMARIZER_CONCURRENCY", "3")
    inner = _fake_by_quote([])
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def slow(prompt_name, inputs, schema, max_retries=2):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return inner(prompt_name, inputs, schema, max_retries)

    monkeypatch.setattr(summarizer, "run_llm", slow)
    summarizer.summarizer_node(srs_doc)
    assert state["peak"] > 1
    assert state["peak"] <= 3


def test_progress_reports_every_batch_then_the_summary(srs_doc, monkeypatch):
    monkeypatch.setenv("SUMMARIZER_BATCH_CHARS", "150")
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote([]))
    seen: list = []
    summarizer.summarizer_node(srs_doc, progress=lambda *a: seen.append(a))

    extracting = [a for a in seen if a[0] == "extracting"]
    total = extracting[0][2]
    assert total >= 2
    assert [d for _, d, _ in extracting] == list(range(0, total + 1))
    assert seen[-1] == ("summarizing", 0, 1)


def test_broken_progress_callback_does_not_stop_extraction(srs_doc, monkeypatch):
    monkeypatch.setattr(summarizer, "run_llm", _fake_by_quote([]))

    def broken(*_a):
        raise RuntimeError("display failed")

    assert summarizer.summarizer_node(srs_doc, progress=broken).requirements


def test_cache_key_changes_with_document_and_model(srs_doc, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "model-a")
    monkeypatch.delenv("SUMMARIZER_CACHE", raising=False)
    key = summarizer.cache_key(srs_doc)
    assert key and key == summarizer.cache_key(srs_doc)

    other = ingest((SRS + "\nID: FR9\nTITLE: New\n").encode(), "srs.txt", "freelancer_srs", "tester")
    assert summarizer.cache_key(other) != key
    monkeypatch.setenv("LLM_MODEL", "model-b")
    assert summarizer.cache_key(srs_doc) != key
    monkeypatch.setenv("SUMMARIZER_CACHE", "0")
    assert summarizer.cache_key(srs_doc) is None
