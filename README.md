# RFQ Automation for VA TECH WABAG

An AI system that turns water treatment tender documents into ready-to-send RFQ (Request for Quotation) Excel packages.

A senior engineer at WABAG takes 2 to 3 days to prepare one RFQ by hand. This system reads the tender documents, pulls out the equipment specs with an LLM, checks them across documents, and fills the right RFQ template. The aim is to cut that work down to hours.

<!-- Screenshot: add a picture of the Projects dashboard or the Project detail page here -->
<!-- ![RFQ Automation dashboard](docs/screenshot.png) -->

## How it works

```
Upload  ->  Classify  ->  Extract  ->  Generate
```

1. Upload: the engineer uploads project documents (PDF, DOCX, XLSX, XLS). Each file is turned into Markdown so the LLM can read it.
2. Classify: the system detects each document's type from its file name.
3. Extract: LLM agents pull out equipment specs and check them across documents. Every value keeps a confidence score and a source reference.
4. Generate: the system fills the matching RFQ Excel template and returns one Excel file.

The LLM layer goes through OpenRouter, with a primary Claude model and a fallback model. A router switches to the fallback on errors and adds the project's AI rules to every request.

## Tech stack

| Part | Tools |
| --- | --- |
| Backend | Python 3.12, FastAPI, SQLAlchemy (async), Pydantic, Alembic |
| AI | LLM agents (document, extraction, validation, generation), OpenRouter |
| Database and storage | PostgreSQL on Supabase |
| Documents | pymupdf4llm, python-docx, openpyxl, xlrd |
| Frontend | React 18, TypeScript, Vite, Tailwind, shadcn/ui, TanStack Query |
| Quality | pytest with an 80% coverage gate, ruff, mypy, pre-commit, SonarCloud |
| CI | GitHub Actions: lint, type check, tests, build, frontend checks, PR guard |

## Project structure

```
backend/
  src/app/agents/     LLM agents and the LLM router
  src/app/services/   ingestion, extraction, validation, generation
  src/app/api/v1/     REST endpoints
  tests/              unit and API tests (no real LLM calls)
  docs/               design notes for intake, LLM router, RFQ generation, testing
frontend/             React + TypeScript single page app
docs/SRS.md           full software requirements spec
```

## Run it locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 20 or newer, a Supabase project and an OpenRouter API key.

Backend:

```bash
cd backend
uv sync --dev
cp .env.example .env        # fill in Supabase and OpenRouter values
uv run alembic upgrade head
make dev                    # API on http://127.0.0.1:8000
make test
```

Frontend:

```bash
cd frontend
npm install
cp .env.example .env
npm run dev
```

The Supabase storage bucket must be created as private first. See `backend/Supabase + PostgreSQL + SQLAlchemy + Alembic setup.md`.

## Full specification

The full requirements spec (features, AI operating rules, RFQ templates, data model and architecture) is in [docs/SRS.md](docs/SRS.md).
