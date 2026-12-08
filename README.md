# Requirement Verification Tool for Freelance Developers

Web application and AI service that extracts structured, quote-grounded requirements from client documents, supports freelancer review and client sign-off/locking, and prepares projects for downstream code verification.

## Repository Layout

- `ai-service/` — Python 3.11+ / FastAPI backend (`schemas.py`, `llm.py`, `intake/`, `agents/summarizer.py`, `projects/`, `prompts/`, `scripts/`, `tests/`)
- `src/` — React + Vite + TypeScript frontend (`api/`, `mocks/`, `pages/`, `types/`)
- `docs/` — [api-contract.md](docs/api-contract.md)
- `.env.example` — Required environment variable names (copy to `.env` locally; never commit `.env`)

## Environment Variables

See `.env.example`:

- `LLM_API_KEY` — API key for your OpenAI-compatible provider (e.g. Groq)
- `LLM_BASE_URL` — OpenAI-compatible base URL (backend defaults to `https://api.groq.com/openai/v1`)
- `LLM_MODEL` — Model ID to invoke (required when running live LLM extraction)
- `FRONTEND_ORIGIN` — Allowed CORS origin for the AI service (defaults to `http://localhost:5173`)
- `VITE_API_BASE_URL` — Backend URL for the frontend (e.g. `http://127.0.0.1:8000`)
- `VITE_USE_MOCKS` — Set to `"true"` to run the frontend with mock JSON stubs instead of the backend

## Running the AI Service

From the repo root:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r ai-service\requirements-dev.txt

cd ai-service
$env:FRONTEND_ORIGIN = "http://localhost:5173"
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Interactive OpenAPI docs are available at `http://127.0.0.1:8000/docs`.

To test a single real LLM call manually (requires `LLM_API_KEY` and `LLM_MODEL`):

```powershell
$env:LLM_API_KEY = "your-key"
$env:LLM_MODEL = "your-model-id"
python ai-service\scripts\smoke_llm.py
```

## Running the Tests

### Backend (`pytest`)

```powershell
cd ai-service
..\.venv\Scripts\python.exe -m pytest -v
```

### Frontend (TypeScript check & production build)

From the repo root:

```powershell
npm ci
npx tsc --noEmit
$env:VITE_USE_MOCKS = "true"
npm run build
```

## Running the Frontend

### With Mock Data (no backend needed)

```powershell
$env:VITE_USE_MOCKS = "true"
npm run dev
```

Open `http://localhost:5173/`.

#### Mock scenarios

In mock mode, `VITE_MOCK_SCENARIO` picks the stub data (default `small`):

| Value | What you get |
|---|---|
| `small` | The original 6-requirement task manager stubs. |
| `large` | 56 requirements for a restaurant finder app (`src/mocks/large/`); the client view has 8 open questions. |
| `v2` | Large data; the client view is version 2 with 4 changed requirements. |
| `invalid_token` | The client review link is rejected (`invalid_token`). |
| `approved` | The client review is already approved and locked. |
| `wrong_status` | The client decision is rejected with `wrong_status`; the page then reloads as approved. |
| `network_error` | Client review loads in the first 1.5 s after page load fail as a network error; Retry succeeds. |

```powershell
$env:VITE_USE_MOCKS = "true"
$env:VITE_MOCK_SCENARIO = "large"
npm run dev
```

Then open `http://localhost:5173/projects/proj_demo_large/review` (freelancer) or
`http://localhost:5173/review/any-token` (client). In mock mode the project ID and token are ignored.

`src/mocks/large/` holds invented data only; it is not copied from any real document.

### Against the Real Backend

Start the AI service on `http://127.0.0.1:8000` (see above), then in another terminal from the repo root:

```powershell
$env:VITE_USE_MOCKS = "false"
$env:VITE_API_BASE_URL = "http://127.0.0.1:8000"
npm run dev
```

Open `http://localhost:5173/`.
