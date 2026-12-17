# Backend

FastAPI service for the WABAG RFQ Automation project. It handles projects, document upload and classification, RFQ generation and the vendor compliance matrix. See the [project README](../README.md) for the overview.

## Setup

```bash
uv sync --dev
cp .env.example .env        # fill in Supabase and OpenRouter values
uv run alembic upgrade head
```

The Supabase storage bucket must exist and be private. See [docs/document-intake.md](docs/document-intake.md), section 7.

## Commands

| Command | What it does |
| --- | --- |
| `make dev` | Run the API with reload on http://127.0.0.1:8000 |
| `make test` | Run the tests with coverage |
| `make lint` | Run ruff and mypy |
| `make format` | Format the code with ruff |

## Docs

- [Database setup](docs/database-setup.md): Supabase, Postgres roles, SQLAlchemy and Alembic
- [Document intake](docs/document-intake.md): upload and classification
- [LLM router](docs/llm-router.md): primary and fallback model
- [RFQ generation](docs/rfq-generation.md): map-reduce extraction and the Excel output
- [Compliance matrix](docs/compliance-matrix.md): checking vendor offers against an RFQ
- [Testing guide](docs/testing-guide.md): trying the API by hand
