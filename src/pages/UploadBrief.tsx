import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { intake, ApiError } from "../api/client";
import type { IntakeResponse, SourceType } from "../types/api";

export default function UploadBrief() {
  const navigate = useNavigate();
  const [file, setFile] = useState<File | null>(null);
  const [sourceType, setSourceType] = useState<SourceType>("client_brief");
  const [uploadedBy] = useState("hamza");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<IntakeResponse | null>(null);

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

  return (
    <main style={{ maxWidth: 720, margin: "40px auto", padding: 16 }}>
      <h1>Upload client brief</h1>

      <form onSubmit={onSubmit} style={{ display: "grid", gap: 12 }}>
        <label>
          <span>File (PDF, DOCX, TXT, MD)</span>
          <input
            type="file"
            accept=".pdf,.docx,.txt,.md"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            disabled={busy}
          />
        </label>

        <label>
          <span>Source type</span>
          <select
            value={sourceType}
            onChange={(e) => setSourceType(e.target.value as SourceType)}
            disabled={busy}
          >
            <option value="client_brief">client_brief</option>
            <option value="freelancer_srs">freelancer_srs</option>
          </select>
        </label>

        <button type="submit" disabled={!file || busy}>
          {busy ? "Processing…" : "Upload & extract"}
        </button>
      </form>

      {error && <p style={{ color: "#b00020", marginTop: 16 }}>{error}</p>}

      {result && (
        <section style={{ marginTop: 24 }}>
          <h2>Extraction result</h2>
          <ul>
            <li>
              <strong>File:</strong> {result.filename}
            </li>
            <li>
              <strong>Pages:</strong> {result.page_count ?? "n/a"}
            </li>
            <li>
              <strong>Chunks:</strong> {result.chunks.length}
            </li>
            <li>
              <strong>SHA-256:</strong> {result.sha256.slice(0, 16)}…
            </li>
          </ul>

          {result.warnings.length > 0 && (
            <div
              role="alert"
              style={{
                padding: 12,
                border: "1px solid #f0b400",
                background: "#fff8e1",
                borderRadius: 4,
                marginTop: 12,
              }}
            >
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
              <h3>Headings found</h3>
              <ul>
                {result.detected.headings.map((h, i) => (
                  <li key={i}>{h}</li>
                ))}
              </ul>
            </>
          )}

          <h3>Chunks (first 5)</h3>
          <ol>
            {result.chunks.slice(0, 5).map((c) => (
              <li key={c.chunk_id} style={{ marginBottom: 8 }}>
                <code>{c.chunk_id}</code> · <em>{c.kind}</em>
                {c.page != null && <> · page {c.page}</>}
                {c.section_heading && <> · § {c.section_heading}</>}
                <div style={{ color: "#555", fontStyle: "italic" }}>
                  {c.text.length > 200 ? c.text.slice(0, 200) + "…" : c.text}
                </div>
              </li>
            ))}
          </ol>

          <button
            onClick={() => navigate("/projects/proj_demo_001")}
            style={{ marginTop: 16 }}
          >
            Continue to requirements review →
          </button>
        </section>
      )}
    </main>
  );
}