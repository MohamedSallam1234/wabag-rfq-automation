"""LLM wiring for the Technical Compliance Matrix: the TCM v5.2 system prompt + its own router.

The TCM prompt replaces (not extends) the F-04 RFQ-extraction rules: it is passed to
:class:`~app.agents.llm.router.ClaudeClient` as its single rule, which the client sends verbatim as
the system prompt. The router is built once at startup (see :mod:`app.main`) with the same primary
/ fallback models as RFQ generation but the TCM-specific reasoning effort.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from openrouter import OpenRouter

from app.agents.llm.router import ClaudeClient, LLMRouter
from app.core.config import Settings

TCM_PROMPT_FILE = Path(__file__).resolve().parents[2] / "agents" / "llm" / "tcm_system_prompt.md"
TCM_SCHEMA_FILE = Path(__file__).resolve().parent / "tcm_matrix.schema.json"


@lru_cache
def load_tcm_prompt() -> str:
    """Return the bundled TCM v5.2 system prompt (read once per process)."""
    return TCM_PROMPT_FILE.read_text(encoding="utf-8")


@lru_cache
def load_tcm_schema() -> dict[str, Any]:
    """Return the matrix JSON schema as a ``{name, strict, schema}`` structured-output config."""
    schema: dict[str, Any] = json.loads(TCM_SCHEMA_FILE.read_text(encoding="utf-8"))
    return schema


def build_tcm_router(settings: Settings, open_router: OpenRouter) -> LLMRouter:
    """Build an :class:`LLMRouter` whose system prompt is exactly the TCM prompt.

    Both clients carry the matrix JSON schema; each decides per model (``TCM_STRUCTURED_OUTPUT``)
    whether to enforce it as a structured output.
    """
    prompt = load_tcm_prompt()
    schema = load_tcm_schema()

    def client(model: str) -> ClaudeClient:
        return ClaudeClient(
            open_router=open_router,
            model=model,
            rules=[prompt],
            reasoning_effort=settings.TCM_REASONING_EFFORT,
            json_schema=schema,
            structured_output=settings.TCM_STRUCTURED_OUTPUT,
        )

    return LLMRouter(client(settings.PRIMARY_MODEL), client(settings.FALLBACK_MODEL))
