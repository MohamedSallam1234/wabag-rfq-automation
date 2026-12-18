# RFQ Automation for VA TECH WABAG

An AI system that turns water treatment tender documents into ready-to-send RFQ (Request for Quotation) Excel packages, and then checks vendor offers against the RFQ.

A senior engineer at WABAG takes 2 to 3 days to prepare one RFQ by hand. This system reads the tender documents, pulls out the equipment specs with an LLM, resolves conflicts between documents, and fills the RFQ datasheet. The aim is to cut that work down to hours.

![Projects dashboard](docs/screenshots/projects-dashboard.png)

## How it works

```
Upload  ->  Classify  ->  Extract  ->  Generate  ->  Compare offers
```

1. Upload: the engineer uploads project documents (PDF, DOCX, XLSX, XLS). Each file is turned into Markdown so the LLM can read it.
2. Classify: the system detects each document's type from its file name.
3. Extract: each document goes to the LLM in its own call, and the calls run in parallel. A merge call then combines the results. It follows a fixed document precedence (the employer's specifications win) and marks conflicts instead of hiding them.
4. Generate: the system writes one Excel datasheet. Every value carries a confidence score, its source document and location, and a status: extracted, conflict, TBD or VTF.
5. Compare offers: the engineer uploads the vendors' technical offers. One LLM call checks every RFQ row against each offer and writes a Technical Compliance Matrix in Excel. Each cell gets Comply, Review, Non-Comply or N/A, with the reasoning, the source page in the offer and a confidence score.

The LLM layer goes through OpenRouter, with a primary model and a fallback model (Claude by default). A router switches to the fallback on errors. When the model supports it, the compliance check asks for output that follows a JSON schema.

## Screenshots

A project page lists its documents, each one classified on upload. Generated RFQ packages and compliance matrices appear in the same list.

![Project documents](docs/screenshots/project-documents.png)

The engineer names the equipment and uploads an RFQ template. The system fills the template from the project's documents.

![Generate RFQ dialog](docs/screenshots/generate-rfq.png)

New projects are created from the dashboard.

![Create project dialog](docs/screenshots/create-project.png)

## Tech stack

| Part | Tools |
| --- | --- |
| Backend | Python 3.12, FastAPI, SQLAlchemy (async), Pydantic, Alembic |
| AI | Map-reduce LLM extraction, JSON answers checked with Pydantic, OpenRouter (Claude by default, with fallback) |
| Database and storage | PostgreSQL on Supabase |
| Documents | pymupdf4llm, python-docx, openpyxl, xlrd |
| Frontend | React 18, TypeScript, Vite, Tailwind, shadcn/ui, TanStack Query |
| Quality | pytest with an 80% coverage gate, ruff, mypy, pre-commit, SonarCloud |
| CI | GitHub Actions: lint, type check, tests, build, frontend checks, PR guard |

## Project structure

```
backend/
  src/app/agents/llm/ LLM router (primary and fallback model)
  src/app/services/   ingestion (parsing, classification), rfq (extraction, merge, Excel),
                      compliance (vendor offer check)
  src/app/api/v1/     REST endpoints
  tests/              unit and API tests (no real LLM calls)
  docs/               design notes: intake, LLM router, RFQ generation, compliance matrix,
                      database setup, testing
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

Create the Supabase storage bucket as private first. See [backend/docs/document-intake.md](backend/docs/document-intake.md) (section 7) and [backend/docs/database-setup.md](backend/docs/database-setup.md).

## Status

Working today: project management, document upload with conversion to Markdown, document classification, map-reduce extraction, Excel output, and the vendor compliance matrix, with a React UI over the API.

Planned, with placeholder modules in the code: a human review workflow, rule-based validation (schema, material codes, engineering checks), PDF output and an admin area.

## Full specification

The full requirements spec (features, AI operating rules, RFQ templates, data model and architecture) is in [docs/SRS.md](docs/SRS.md).
