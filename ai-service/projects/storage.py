"""SQLite persistence for projects, immutable versions, and client approvals."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from schemas import ApprovalRecord, NormalizedDoc, Requirement, RequirementList

from .status import WrongStatusError, ensure_transition

DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "data" / "reqverify.sqlite"


class ProjectNotFoundError(Exception):
    code = "not_found"


class InvalidTokenError(Exception):
    code = "invalid_token"


def canonical_requirements_hash(requirements: list[Requirement]) -> str:
    """Compute SHA-256 hex digest of the canonical JSON for a requirement list."""
    payload = [req.model_dump(mode="json") for req in requirements]
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProjectStore:
    """Thread-safe SQLite store for projects, versions, and approvals."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    project_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    current_version INTEGER NOT NULL DEFAULT 0,
                    source_type TEXT NOT NULL,
                    uploaded_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    normalized_doc_json TEXT NOT NULL,
                    warnings_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL REFERENCES projects(project_id),
                    version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    requirements_json TEXT NOT NULL,
                    assumptions_json TEXT NOT NULL,
                    send_token TEXT UNIQUE,
                    frozen INTEGER NOT NULL DEFAULT 0,
                    client_comment TEXT,
                    client_answers_json TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(project_id, version)
                );

                CREATE TABLE IF NOT EXISTS approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL REFERENCES projects(project_id),
                    version INTEGER NOT NULL,
                    requirements_hash TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    approver_name TEXT NOT NULL,
                    approver_email TEXT NOT NULL,
                    UNIQUE(project_id, version)
                );

                CREATE TABLE IF NOT EXISTS summary_cache (
                    cache_key TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def create_project(
        self,
        *,
        project_id: str,
        name: str,
        doc: NormalizedDoc,
    ) -> None:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO projects (
                    project_id, name, status, current_version,
                    source_type, uploaded_by, created_at,
                    normalized_doc_json, warnings_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    name,
                    "processing",
                    0,
                    doc.source_type,
                    doc.uploaded_by,
                    now,
                    doc.model_dump_json(),
                    json.dumps(doc.warnings),
                ),
            )

    def complete_processing(self, project_id: str, req_list: RequirementList) -> None:
        now = _utc_now_iso()
        reqs_json = json.dumps(
            [r.model_dump(mode="json") for r in req_list.requirements]
        )
        assumptions_json = json.dumps(req_list.assumptions)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT status FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row is None:
                raise ProjectNotFoundError("Project not found.")
            ensure_transition(row["status"], "ready_for_review")
            conn.execute(
                """
                INSERT INTO versions (
                    project_id, version, status, summary,
                    requirements_json, assumptions_json, frozen, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    1,
                    "ready_for_review",
                    req_list.summary,
                    reqs_json,
                    assumptions_json,
                    0,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE projects
                SET status = ?, current_version = ?
                WHERE project_id = ?
                """,
                ("ready_for_review", 1, project_id),
            )

    # ---- Saved Summarizer results (same document + model + prompts => same result) ----
    def get_cached_summary(self, cache_key: str) -> Optional[RequirementList]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM summary_cache WHERE cache_key = ?", (cache_key,)
            ).fetchone()
        if row is None:
            return None
        try:
            return RequirementList.model_validate_json(row["result_json"])
        except ValueError:
            return None  # saved by an older schema: ignore it and extract again

    def save_cached_summary(self, cache_key: str, result: RequirementList) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO summary_cache (cache_key, result_json, created_at) VALUES (?, ?, ?)",
                (cache_key, result.model_dump_json(), _utc_now_iso()),
            )

    def add_warning(self, project_id: str, message: str) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT warnings_json FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row is None:
                return
            warnings = json.loads(row["warnings_json"])
            warnings.append(message)
            conn.execute(
                "UPDATE projects SET warnings_json = ? WHERE project_id = ?",
                (json.dumps(warnings), project_id),
            )

    def fail_processing(self, project_id: str, message: str) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT status, warnings_json FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                return
            ensure_transition(row["status"], "failed")
            warnings = json.loads(row["warnings_json"])
            warnings.append(message)
            conn.execute(
                """
                UPDATE projects
                SET status = ?, warnings_json = ?
                WHERE project_id = ?
                """,
                ("failed", json.dumps(warnings), project_id),
            )

    def fail_interrupted(self) -> int:
        """Mark projects left in "processing" by a previous server run as failed.

        Extraction runs as an in-process background task, so a restart kills it and the
        project would otherwise say "processing" forever. As "failed" it can be retried.
        Returns how many projects were changed.
        """
        message = (
            "Requirement extraction failed: it was interrupted because the server restarted."
        )
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT project_id, warnings_json FROM projects WHERE status = 'processing'"
            ).fetchall()
            for row in rows:
                warnings = json.loads(row["warnings_json"])
                warnings.append(message)
                conn.execute(
                    "UPDATE projects SET status = 'failed', warnings_json = ? WHERE project_id = ?",
                    (json.dumps(warnings), row["project_id"]),
                )
        return len(rows)

    def restart_processing(self, project_id: str) -> NormalizedDoc:
        """Move a failed project back to "processing" and return its stored document.

        Earlier failure messages are dropped so the page shows only the new outcome.
        """
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT status, warnings_json, normalized_doc_json FROM projects WHERE project_id = ?",
                (project_id,),
            ).fetchone()
            if row is None:
                raise ProjectNotFoundError("Project not found.")
            ensure_transition(row["status"], "processing")
            warnings = [
                w
                for w in json.loads(row["warnings_json"])
                if not w.startswith("Requirement extraction failed")
            ]
            conn.execute(
                "UPDATE projects SET status = ?, warnings_json = ? WHERE project_id = ?",
                ("processing", json.dumps(warnings), project_id),
            )
            return NormalizedDoc.model_validate_json(row["normalized_doc_json"])

    def list_projects(self, limit: int = 200) -> list[dict[str, Any]]:
        """Newest first, with the requirement count of each project's current version."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT p.project_id, p.name, p.status, p.current_version, p.source_type,
                       p.created_at, v.requirements_json
                FROM projects p
                LEFT JOIN versions v
                  ON v.project_id = p.project_id AND v.version = p.current_version
                ORDER BY p.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "project_id": r["project_id"],
                "name": r["name"],
                "status": r["status"],
                "current_version": int(r["current_version"]),
                "source_type": r["source_type"],
                "created_at": datetime.fromisoformat(r["created_at"]),
                "requirement_count": len(json.loads(r["requirements_json"])) if r["requirements_json"] else 0,
            }
            for r in rows
        ]

    def get_project(self, project_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row is None:
                raise ProjectNotFoundError("Project not found.")
            return self._row_to_project(row)

    def get_version(self, project_id: str, version: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM versions WHERE project_id = ? AND version = ?",
                (project_id, version),
            ).fetchone()
            return self._row_to_version(row) if row is not None else None

    def get_version_by_token(self, token: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if not token:
            raise InvalidTokenError("This link is invalid or has expired.")
        with self._lock, self._connect() as conn:
            vrow = conn.execute(
                "SELECT * FROM versions WHERE send_token = ?", (token,)
            ).fetchone()
            if vrow is None:
                raise InvalidTokenError("This link is invalid or has expired.")
            prow = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (vrow["project_id"],)
            ).fetchone()
            if prow is None:
                raise ProjectNotFoundError("Project not found.")
            return self._row_to_project(prow), self._row_to_version(vrow)

    def save_review(
        self,
        *,
        project_id: str,
        expected_version: int,
        updated_requirements: list[Requirement],
    ) -> tuple[int, str]:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            prow = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if prow is None:
                raise ProjectNotFoundError("Project not found.")

            status = prow["status"]
            current_version = int(prow["current_version"])
            if status not in ("ready_for_review", "changes_requested", "approved_locked"):
                raise WrongStatusError(
                    f"Cannot review project while status is '{status}'."
                )
            if expected_version != current_version:
                raise WrongStatusError(
                    f"Version mismatch: expected {current_version}, got {expected_version}."
                )

            vrow = conn.execute(
                "SELECT * FROM versions WHERE project_id = ? AND version = ?",
                (project_id, current_version),
            ).fetchone()
            if vrow is None:
                raise ProjectNotFoundError("Project version not found.")

            if status == "ready_for_review":
                if vrow["frozen"]:
                    raise WrongStatusError("Frozen versions cannot be modified.")
                reqs_json = json.dumps(
                    [r.model_dump(mode="json") for r in updated_requirements]
                )
                conn.execute(
                    """
                    UPDATE versions
                    SET requirements_json = ?
                    WHERE project_id = ? AND version = ? AND frozen = 0
                    """,
                    (reqs_json, project_id, current_version),
                )
                return current_version, "ready_for_review"

            # Fork a new immutable-backed draft version from changes_requested or approved_locked.
            if status == "changes_requested":
                ensure_transition(status, "ready_for_review")
            elif status == "approved_locked":
                ensure_transition(status, "superseded")

            new_version = current_version + 1
            for req in updated_requirements:
                req.version = new_version
            reqs_json = json.dumps(
                [r.model_dump(mode="json") for r in updated_requirements]
            )

            # Mark prior version superseded (approved rows & frozen requirements remain intact).
            conn.execute(
                "UPDATE versions SET status = ? WHERE project_id = ? AND version = ?",
                ("superseded", project_id, current_version),
            )
            conn.execute(
                """
                INSERT INTO versions (
                    project_id, version, status, summary,
                    requirements_json, assumptions_json, frozen, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_id,
                    new_version,
                    "ready_for_review",
                    vrow["summary"],
                    reqs_json,
                    vrow["assumptions_json"],
                    0,
                    now,
                ),
            )
            conn.execute(
                "UPDATE projects SET status = ?, current_version = ? WHERE project_id = ?",
                ("ready_for_review", new_version, project_id),
            )
            return new_version, "ready_for_review"

    def freeze_and_send(self, project_id: str, token: str) -> int:
        with self._lock, self._connect() as conn:
            prow = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
            if prow is None:
                raise ProjectNotFoundError("Project not found.")
            ensure_transition(prow["status"], "sent_to_client")
            version = int(prow["current_version"])
            conn.execute(
                """
                UPDATE versions
                SET status = ?, frozen = 1, send_token = ?
                WHERE project_id = ? AND version = ?
                """,
                ("sent_to_client", token, project_id, version),
            )
            conn.execute(
                "UPDATE projects SET status = ? WHERE project_id = ?",
                ("sent_to_client", project_id),
            )
            return version

    def record_client_decision(
        self,
        *,
        token: str,
        decision: str,
        comment: Optional[str],
        answers: Optional[list[dict[str, Any]]],
        approver_name: str,
        approver_email: str,
    ) -> tuple[str, Optional[ApprovalRecord]]:
        now = _utc_now_iso()
        with self._lock, self._connect() as conn:
            if not token:
                raise InvalidTokenError("This link is invalid or has expired.")
            vrow = conn.execute(
                "SELECT * FROM versions WHERE send_token = ?", (token,)
            ).fetchone()
            if vrow is None:
                raise InvalidTokenError("This link is invalid or has expired.")
            prow = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (vrow["project_id"],)
            ).fetchone()
            if prow is None:
                raise ProjectNotFoundError("Project not found.")

            project_id = prow["project_id"]
            version = int(vrow["version"])
            if (
                vrow["status"] != "sent_to_client"
                or prow["status"] != "sent_to_client"
                or version != int(prow["current_version"])
            ):
                raise WrongStatusError(
                    "This version is no longer open for a client decision."
                )

            if decision == "changes_requested":
                ensure_transition("sent_to_client", "changes_requested")
                conn.execute(
                    """
                    UPDATE versions
                    SET status = ?, client_comment = ?, client_answers_json = ?
                    WHERE project_id = ? AND version = ?
                    """,
                    (
                        "changes_requested",
                        comment,
                        json.dumps(answers or []),
                        project_id,
                        version,
                    ),
                )
                conn.execute(
                    "UPDATE projects SET status = ? WHERE project_id = ?",
                    ("changes_requested", project_id),
                )
                return "changes_requested", None

            if decision == "approve":
                ensure_transition("sent_to_client", "approved_locked")
                reqs = [
                    Requirement.model_validate(item)
                    for item in json.loads(vrow["requirements_json"])
                ]
                req_hash = canonical_requirements_hash(reqs)
                conn.execute(
                    """
                    INSERT INTO approvals (
                        project_id, version, requirements_hash,
                        approved_at, approver_name, approver_email
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        project_id,
                        version,
                        req_hash,
                        now,
                        approver_name,
                        approver_email,
                    ),
                )
                conn.execute(
                    "UPDATE versions SET status = ?, frozen = 1 WHERE project_id = ? AND version = ?",
                    ("approved_locked", project_id, version),
                )
                conn.execute(
                    "UPDATE projects SET status = ? WHERE project_id = ?",
                    ("approved_locked", project_id),
                )
                record = ApprovalRecord(
                    version=version,
                    requirements_hash=req_hash,
                    approved_at=datetime.fromisoformat(now),
                    approver_name=approver_name,
                    approver_email=approver_email,
                )
                return "approved_locked", record

            raise ValueError(f"Unsupported decision: {decision!r}")

    def get_approval(self, project_id: str, version: int) -> Optional[ApprovalRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM approvals WHERE project_id = ? AND version = ?",
                (project_id, version),
            ).fetchone()
            if row is None:
                return None
            return ApprovalRecord(
                version=int(row["version"]),
                requirements_hash=row["requirements_hash"],
                approved_at=datetime.fromisoformat(row["approved_at"]),
                approver_name=row["approver_name"],
                approver_email=row["approver_email"],
            )

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "project_id": row["project_id"],
            "name": row["name"],
            "status": row["status"],
            "current_version": int(row["current_version"]),
            "source_type": row["source_type"],
            "uploaded_by": row["uploaded_by"],
            "created_at": datetime.fromisoformat(row["created_at"]),
            "warnings": json.loads(row["warnings_json"]),
        }

    @staticmethod
    def _row_to_version(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "project_id": row["project_id"],
            "version": int(row["version"]),
            "status": row["status"],
            "summary": row["summary"],
            "requirements": [
                Requirement.model_validate(item)
                for item in json.loads(row["requirements_json"])
            ],
            "assumptions": json.loads(row["assumptions_json"]),
            "frozen": bool(row["frozen"]),
            "client_comment": row["client_comment"],
            "created_at": datetime.fromisoformat(row["created_at"]),
        }
