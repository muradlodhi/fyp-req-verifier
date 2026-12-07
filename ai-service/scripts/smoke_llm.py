"""Manual smoke test for run_llm() against a real OpenAI-compatible endpoint.

Usage (from repo root or ai-service/):
    set LLM_API_KEY=...
    set LLM_MODEL=llama-3.3-70b-versatile
    python ai-service/scripts/smoke_llm.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

AI_SERVICE_DIR = Path(__file__).resolve().parents[1]
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

from llm import run_llm  # noqa: E402
from schemas import RequirementList  # noqa: E402


def main() -> None:
    sample_input = {
        "doc_id": "smoke-001",
        "filename": "smoke_brief.txt",
        "source_type": "client_brief",
        "raw_text": (
            "Users must be able to register with an email and password. "
            "The API should respond quickly on the task list endpoint."
        ),
        "chunks": [
            {
                "chunk_id": "c001",
                "text": (
                    "Users must be able to register with an email and password. "
                    "The API should respond quickly on the task list endpoint."
                ),
                "start_char": 0,
                "end_char": 115,
                "kind": "paragraph",
            }
        ],
    }

    result = run_llm("summarizer_v1", sample_input, RequirementList)
    print(json.dumps(result.model_dump(mode="json"), indent=2))


if __name__ == "__main__":
    main()
