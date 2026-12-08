"""Allowed project status transitions."""
from __future__ import annotations

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "processing": {"ready_for_review", "failed"},
    "ready_for_review": {"sent_to_client"},
    "sent_to_client": {"changes_requested", "approved_locked"},
    "changes_requested": {"ready_for_review"},
    "approved_locked": {"superseded"},
    "superseded": set(),
    "failed": {"processing"},  # retry after a failed extraction
}


class WrongStatusError(Exception):
    """Raised when an operation or transition is invalid for the current status."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "wrong_status"


def ensure_transition(current_status: str, target_status: str) -> None:
    """Validate a project status transition against the state machine."""
    allowed = ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        raise WrongStatusError(
            f"Cannot transition from '{current_status}' to '{target_status}'."
        )
