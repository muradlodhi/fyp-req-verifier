import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { createProject, intake, ApiError } from "../api/client";
import type { IntakeResponse, SourceType } from "../types/api";

const PREVIEW_CHUNKS = 10;
const PREVIEW_TEXT = 600; // long enough to show a whole FR/QR block

export default function UploadBrief() {
  const navigate = useNavigate();
  const [file, setFile] = useState<File | null>(null);
  const [sourceType, setSourceType] = useState<SourceType>("client_brief");
  const [uploadedBy] = useState("hamza");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<IntakeResponse | null>(null);

  // Create the real project from the same file: Intake runs again on the
  // server and the Summarizer starts in the background.
  async function onContinue() {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      const project = await createProject(file, sourceType, uploadedBy);
      navigate(`/projects/${project.project_id}`);
    } catch (err) {
      if (err instanceof ApiError) setError(err.message);
      else setError("Could not create the project. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const doc = await intake(file, sourceType, uploadedBy);
      setResult(doc);
    } catch (err) {
      if (err instanceof ApiError) setError(err.message);
      else setError("Something went wrong. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  // Show what the Summarizer will mostly work from: skip the cover page,
  // the table of contents and bare headings (headings are listed above).
  const contentChunks = (result?.chunks ?? []).filter(
    (c) => c.kind !== "heading" && c.section_role !== "front_matter" && c.section_role !== "toc"
  );
  // When the document defines requirement IDs (FR6, QR1 ...), list those blocks.
  const requirementChunks = contentChunks.filter((c) => c.defines_ref);
  const shownChunks = requirementChunks.length > 0 ? requirementChunks : contentChunks;
  const shownLabel = requirementChunks.length > 0 ? "Requirement chunks" : "Content chunks";
  const skippedChunks = (result?.chunks.length ?? 0) - contentChunks.length;

  return (
    <main>
      <section className="card">
        <h1 className="page-title">Upload client brief</h1>
        <p className="page-subtitle">
          Extract clean, chunked document text with verified source offsets before generating requirements.
        </p>

        <form onSubmit={onSubmit} className="form-grid">
          <label className="field">
            <span className="field-label">Document file</span>
            <div className="dropzone">
              <input
                type="file"
                accept=".pdf,.docx,.txt,.md"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                disabled={busy}
              />
              <span className="dropzone-hint">
                Supported formats: PDF, DOCX, TXT, MD (max 10 MB)
              </span>
            </div>
          </label>

          <label className="field">
            <span className="field-label">Source type</span>
            <select
              className="select-input"
              value={sourceType}
              onChange={(e) => setSourceType(e.target.value as SourceType)}
              disabled={busy}
            >
              <option value="client_brief">Client brief (client_brief)</option>
              <option value="freelancer_srs">Freelancer SRS (freelancer_srs)</option>
            </select>
          </label>

          <div>
            <button type="submit" className="btn btn-primary" disabled={!file || busy}>
              {busy ? "Processing…" : "Upload & extract"}
            </button>
          </div>
        </form>

        {error && (
          <div role="alert" className="alert alert-error">
            <strong>Upload failed:</strong> {error}
          </div>
        )}
      </section>

      {result && (
        <section className="card">
          <h2 className="section-title">Extraction result</h2>

          <div className="stat-grid">
            <div className="stat-box">
              <div className="stat-label">File</div>
              <div className="stat-value">{result.filename}</div>
            </div>
            <div className="stat-box">
              <div className="stat-label">Pages</div>
              <div className="stat-value">{result.page_count ?? "n/a"}</div>
            </div>
            <div className="stat-box">
              <div className="stat-label">Chunks</div>
              <div className="stat-value">{result.chunks.length}</div>
            </div>
            <div className="stat-box">
              <div className="stat-label">SHA-256</div>
              <div className="stat-value">
                <code>{result.sha256.slice(0, 16)}…</code>
              </div>
            </div>
          </div>

          {result.warnings.length > 0 && (
            <div role="alert" className="alert alert-warning">
              <strong>Warnings</strong>
              <ul>
                {result.warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          {result.detected.headings.length > 0 && (
            <>
              <h3 className="subsection-title">Headings found</h3>
              <div className="tag-row">
                {result.detected.headings.map((h, i) => (
                  <span key={i} className="badge badge-neutral">
                    {h}
                  </span>
                ))}
              </div>
            </>
          )}

          <h3 className="subsection-title">
            {shownLabel}{" "}
            {shownChunks.length > PREVIEW_CHUNKS
              ? `(first ${PREVIEW_CHUNKS} of ${shownChunks.length})`
              : `(${shownChunks.length})`}
          </h3>
          <p className="muted">
            {result.chunks.length} chunks in total.
            {skippedChunks > 0 && ` ${skippedChunks} cover, table-of-contents and heading chunks are hidden here.`}
          </p>
          <ol className="chunk-list">
            {shownChunks.slice(0, PREVIEW_CHUNKS).map((c) => (
              <li key={c.chunk_id} className="chunk-item">
                <div className="chunk-meta">
                  <span className="chunk-id">{c.chunk_id}</span>
                  <span className="badge">{c.kind}</span>
                  {c.defines_ref && <span className="badge badge-neutral">{c.defines_ref}</span>}
                  {c.section_role && c.section_role !== "body" && (
                    <span className="badge badge-neutral">{c.section_role}</span>
                  )}
                  {c.page != null && <span>page {c.page}</span>}
                  {c.section_heading && <span>§ {c.section_heading}</span>}
                  {c.requirement_refs && c.requirement_refs.length > 0 && (
                    <span>refs {c.requirement_refs.join(", ")}</span>
                  )}
                  {c.contains_pii && (
                    <span
                      className="badge badge-warning"
                      title="Personal data (ID number, email or phone) was replaced with a placeholder"
                    >
                      personal data hidden
                    </span>
                  )}
                </div>
                <div className="chunk-text">
                  {c.text.length > PREVIEW_TEXT ? c.text.slice(0, PREVIEW_TEXT) + "…" : c.text}
                </div>
              </li>
            ))}
          </ol>

          <div className="actions-row">
            <button className="btn btn-primary" onClick={onContinue} disabled={busy || !file}>
              {busy ? "Creating project…" : "Extract requirements →"}
            </button>
          </div>
        </section>
      )}
    </main>
  );
}
