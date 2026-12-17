"""Per-model capability lookup against OpenRouter's model catalogue.

OpenRouter lists, for every model, the request parameters at least one of its provider endpoints
supports. Callers that send ``provider.require_parameters`` are then routed only to those
endpoints, so a model listed here can be sent a strict ``response_format`` safely.
"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
from openrouter import OpenRouter
from openrouter.errors import NoResponseError, OpenRouterError
from pydantic import ValidationError

logger = logging.getLogger(__name__)

STRUCTURED_OUTPUTS_PARAMETER = "structured_outputs"
_CACHE_TTL_S = 3600.0
_LOOKUP_TIMEOUT_MS = 15_000

_lock = asyncio.Lock()
_cache: tuple[float, frozenset[str]] | None = None


def clear_cache() -> None:
    """Forget the cached catalogue (tests, or to pick up a provider change immediately)."""
    global _cache  # noqa: PLW0603 — a module-level cache shared by every client
    _cache = None


async def _structured_output_models(open_router: OpenRouter) -> frozenset[str] | None:
    """Return the ids of models supporting structured outputs, or ``None`` if the lookup failed.

    A successful lookup is cached for an hour; a failed one is not, so the next call retries.
    """
    global _cache  # noqa: PLW0603 — a module-level cache shared by every client
    async with _lock:
        if _cache is not None and time.monotonic() - _cache[0] < _CACHE_TTL_S:
            return _cache[1]
        try:
            response = await open_router.models.list_async(
                supported_parameters=STRUCTURED_OUTPUTS_PARAMETER,
                timeout_ms=_LOOKUP_TIMEOUT_MS,
            )
        except (OpenRouterError, NoResponseError, httpx.HTTPError, ValidationError) as exc:
            logger.warning("could not list models supporting structured outputs: %s", exc)
            return None
        if response is None:
            logger.warning("model list for structured outputs came back empty")
            return None
        models = frozenset(model.id for model in response.result.data)
        _cache = (time.monotonic(), models)
        return models


async def supports_structured_outputs(open_router: OpenRouter, model: str) -> bool:
    """Return whether ``model`` has an OpenRouter endpoint that enforces a JSON schema.

    A failed lookup returns ``False``: the caller then keeps its free-text path, so an
    unreachable catalogue never blocks a request.
    """
    models = await _structured_output_models(open_router)
    return models is not None and model in models
