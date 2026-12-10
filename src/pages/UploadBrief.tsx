import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { createProject, intake } from "../api/client";
import type { IntakeResponse, SourceType } from "../types/api";
import { ErrorPanel } from "../components/ErrorPanel";
import { useToast } from "../components/Toast";
import { friendlyError, type FriendlyError } from "../lib/errors";
import { SOURCE_TYPE } from "../lib/status";

const PREVIEW_CHUNKS = 10;
const PREVIEW_TEXT = 600; // long enough to show a whole FR/QR block
const MAX_BYTES = 10 * 1024 * 1024;
const ALLOWED = [".pdf", ".docx", ".txt", ".md"];

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Checks type and size in the browser so a bad file fails instantly, not after uploading. */
function checkFile(f: File): string | null {
  const ext = f.name.slice(f.name.lastIndexOf(".")).toLowerCase();
  if (!ALLOWED.includes(ext)) return `“${f.name}” isn't a supported file. Use a PDF, Word (.docx), TXT or Markdown file.`;
  if (f.size > MAX_BYTES) return `“${f.name}” is ${formatSize(f.size)}. The limit is 10 MB.`;
  if (f.size === 0) return `“${f.name}” is empty.`;
  return null;
}

export default function UploadBrief() {
  const navigate = useNavigate();
  const toast = useToast();
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [sourceType, setSourceType] = useState<SourceType>("client_brief");
  const [uploadedBy] = useState("hamza");
  const [busy, setBusy] = useState<"create" | "preview" | null>(null);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
  const [result, setResult] = useState<IntakeResponse | null>(null);

  useEffect(() => {
    document.title = "New project · Requirement Verification Tool";
  }, []);

  function pickFile(f: File | null) {
    setResult(null);
    setError(null);
    if (!f) {
      setFile(null);
      setFileError(null);
      return;
    }
    const problem = checkFile(f);
    setFileError(problem);
    setFile(problem ? null : f);
  }

  // One step: create the project and go straight to its progress page.
  async function onExtract() {
    if (!file) return;
    setBusy("create");
    setError(null);
    try {
      const project = await createProject(file, sourceType, uploadedBy);
      toast("Upload complete. Extracting requirements…", { tone: "success" });
      navigate(`/projects/${project.project_id}`);
    } catch (err) {
      setError(friendlyError(err, "Could not create the project. Please try again."));
    } finally {
      setBusy(null);
    }
  }

  // Optional: look at the extracted text before spending LLM calls on it.
  async function onPreview() {
    if (!file) return;
    setBusy("preview");
    setError(null);
    setResult(null);
    try {
      setResult(await intake(file, sourceType, uploadedBy));
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setBusy(null);
    }
  }

  // Show what the Summarizer will mostly work from: skip the cover page,
  // the table of contents and bare headings (headings are listed above).
  const contentChunks = (result?.chunks ?? []).filter(
    (c) => c.kind !== "heading" && c.section_role !== "front_matter" && c.section_role !== "toc",
  );
  // When the document defines requirement IDs (FR6, QR1 ...), list those blocks.
  const requirementChunks = contentChunks.filter((c) => c.defines_ref);
  const shownChunks = requirementChunks.length > 0 ? requirementChunks : contentChunks;
  const shownLabel = requirementChunks.length > 0 ? "Requirement chunks" : "Content chunks";
  const skippedChunks = (result?.chunks.length ?? 0) - contentChunks.length;

  return (
    <main>
      <section className="card">
        <span className="hero-eyebrow">
          <span className="hero-eyebrow__dot">AI</span>
          Requirement extraction
        </span>
        <h1 className="page-title">New project</h1>
        <p className="page-subtitle">
          Upload a document and the AI pulls out every requirement, with the exact quote it came from, ready for you to
          review.
        </p>
        <ol className="steps" aria-label="Workflow">
          <li className="steps__current">Upload</li>
          <li>Extract</li>
          <li>Review</li>
          <li>Send to client</li>
        </ol>

        <form
          className="form-grid"
          onSubmit={(e) => {
            e.preventDefault();
            void onExtract();
          }}
        >
          <div className="field">
            <span className="field-label" id="file-label">
              Document
            </span>
            <label
              className={["dropzone", dragging && "dropzone--active", file && "dropzone--filled", fileError && "dropzone--error"]
                .filter(Boolean)
                .join(" ")}
            >
              <input
                type="file"
                accept={ALLOWED.join(",")}
                aria-labelledby="file-label"
                aria-describedby="file-hint"
                aria-invalid={fileError ? true : undefined}
                onChange={(e) => pickFile(e.target.files?.[0] ?? null)}
                onDragEnter={() => setDragging(true)}
                onDragLeave={() => setDragging(false)}
                onDrop={() => setDragging(false)}
                disabled={!!busy}
              />
              <span className="dropzone-icon" aria-hidden="true">
                {file ? (
                  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                    <path d="M14 2v6h6" />
                    <path d="m9 15 2 2 4-4" />
                  </svg>
                ) : (
                  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M12 16V4" />
                    <path d="m7 9 5-5 5 5" />
                    <path d="M20 16v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3" />
                  </svg>
                )}
              </span>
              {file ? (
                <>
                  <span className="dropzone-title">{file.name}</span>
                  <span className="dropzone-hint" id="file-hint">
                    {formatSize(file.size)} · <strong className="dropzone-link">Choose a different file</strong>
                  </span>
                </>
              ) : (
                <>
                  <span className="dropzone-title">
                    <strong className="dropzone-link">Click to upload</strong> or drag and drop
                  </span>
                  <span className="dropzone-hint" id="file-hint">
                    PDF, Word (.docx), TXT or Markdown · up to 10 MB
                  </span>
                </>
              )}
            </label>
            {fileError && (
              <p className="field-error" role="alert">
                {fileError}
              </p>
            )}
          </div>

          <fieldset className="field choice-group" disabled={!!busy}>
            <legend className="field-label">What kind of document is it?</legend>
            <div className="choice-grid">
              {(Object.keys(SOURCE_TYPE) as SourceType[]).map((key) => (
                <label key={key} className={sourceType === key ? "choice choice--selected" : "choice"}>
                  <input
                    type="radio"
                    name="source-type"
                    value={key}
                    checked={sourceType === key}
                    onChange={() => setSourceType(key)}
                  />
                  <span className="choice__label">{SOURCE_TYPE[key].label}</span>
                  <span className="choice__hint">{SOURCE_TYPE[key].hint}</span>
                </label>
              ))}
            </div>
          </fieldset>

          <div className="form-actions">
            <button type="submit" className="btn btn-primary btn-large" disabled={!file || !!busy}>
              {busy === "create" ? (
                <>
                  <span className="spinner spinner--on-primary" aria-hidden="true" /> Uploading…
                </>
              ) : (
                "Extract requirements →"
              )}
            </button>
            <button type="button" className="link-button" disabled={!file || !!busy} onClick={() => void onPreview()}>
              {busy === "preview" ? "Reading the document…" : "Preview the extracted text first"}
            </button>
          </div>
        </form>

        {error && (
          <div className="stack-top">
            <ErrorPanel error={error} onRetry={() => void onExtract()} busy={!!busy} />
          </div>
        )}
      </section>

      {result && (
        <section className="card">
          <h2 className="section-title">Text preview</h2>
          <p className="muted">
            This is the text the AI will read. If it looks wrong (missing pages, garbled tables), fix the document
            before extracting.
          </p>

          <div className="stat-grid">
            <div className="stat-box">
              <div className="stat-label">File</div>
              <div className="stat-value stat-value--plain">{result.filename}</div>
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
            <button className="btn btn-primary" onClick={() => void onExtract()} disabled={!!busy || !file}>
              {busy === "create" ? "Uploading…" : "Looks good, extract requirements →"}
            </button>
          </div>
        </section>
      )}
    </main>
  );
}
