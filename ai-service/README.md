# Intake Agent

Turns an uploaded PDF, DOCX, TXT or MD file into a clean, chunked `NormalizedDoc`
that the Summarizer can trust. Plain Python, no LLM calls.

## Run it

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

python -m pytest -q                     # run the tests
uvicorn main:app --reload               # start the API on http://127.0.0.1:8000
```

Try it:

```bash
curl -F file=@brief.docx -F source_type=client_brief -F uploaded_by=moiz \
     http://127.0.0.1:8000/intake
```

From Python:

```python
from intake import ingest
doc = ingest(open("brief.pdf", "rb").read(), "brief.pdf", "client_brief", "moiz")
for c in doc.chunks:
    assert doc.raw_text[c.start_char:c.end_char] == c.text   # always true
```

To mount it in Murad's app: `app.include_router(intake.router.router)`.

## What it guarantees

* `raw_text` is the CLEANED text. Cleaning happens before offsets are computed.
* For every chunk, `raw_text[start_char:end_char] == chunk.text`. `NormalizedDoc`
  checks this in a Pydantic validator, so a bug raises instead of passing bad data on.
* Chunks are in order, never overlap, and every non-whitespace character of
  `raw_text` belongs to a chunk.
* Document text is data. Nothing in it is executed or followed. Text like
  "ignore previous instructions" is kept and flagged with a warning.

## Responses

| Situation | Result |
|---|---|
| Bad `source_type`, missing `uploaded_by` or file, empty file, wrong or unsupported type, corrupt or password-protected file | 400 `{"detail": {"code", "message"}}` |
| File over 10 MB, or PDF over 300 pages | 413 |
| PDF with no text layer (scanned) | 200, `chunks: []`, warning `no extractable text, possible scanned PDF` |
| Anything unexpected | 500 with a generic message. Document text is never logged |

## Known limits

* No OCR. Scanned pages are reported, not guessed.
* PDF tables are read as plain text lines (cell structure may be lost). DOCX and
  Markdown tables are kept as `a | b` rows.
* Headings in PDFs are found from font size and bold, so unusual layouts can be missed.
  Multi-column PDFs may read in the wrong order.
* A paragraph that continues across a PDF page break becomes two chunks.
* Run behind a proxy that limits request size too: the multipart body is buffered
  by the server before the endpoint can reject it.
