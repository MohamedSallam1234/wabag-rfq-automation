"""Tests for the OpenRouter model-catalogue lookup behind structured-output auto-detection."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.agents.llm import capabilities
from app.agents.llm.capabilities import supports_structured_outputs


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    capabilities.clear_cache()
    yield
    capabilities.clear_cache()


def _open_router(*model_ids: str) -> tuple[MagicMock, AsyncMock]:
    list_async = AsyncMock(
        return_value=SimpleNamespace(
            result=SimpleNamespace(data=[SimpleNamespace(id=m) for m in model_ids])
        )
    )
    open_router = MagicMock()
    open_router.models.list_async = list_async
    return open_router, list_async


async def test_listed_model_supports_structured_outputs() -> None:
    open_router, list_async = _open_router("openai/gpt-5.5", "anthropic/claude-opus-4.8")

    assert await supports_structured_outputs(open_router, "openai/gpt-5.5") is True
    kwargs = list_async.call_args.kwargs
    assert kwargs["supported_parameters"] == "structured_outputs"
    assert kwargs["timeout_ms"] > 0  # a hung catalogue must not hold up the LLM call


async def test_unlisted_model_does_not_support_structured_outputs() -> None:
    open_router, _ = _open_router("openai/gpt-5.5")

    assert await supports_structured_outputs(open_router, "z-ai/glm-5.3-flash") is False


async def test_catalogue_is_cached_across_models() -> None:
    open_router, list_async = _open_router("openai/gpt-5.5")

    await supports_structured_outputs(open_router, "openai/gpt-5.5")
    await supports_structured_outputs(open_router, "moonshotai/kimi-k3")

    list_async.assert_awaited_once()


async def test_cache_expires_after_the_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    open_router, list_async = _open_router("openai/gpt-5.5")
    now = [1000.0]
    monkeypatch.setattr(capabilities.time, "monotonic", lambda: now[0])

    await supports_structured_outputs(open_router, "openai/gpt-5.5")
    now[0] += capabilities._CACHE_TTL_S + 1
    await supports_structured_outputs(open_router, "openai/gpt-5.5")

    assert list_async.await_count == 2


async def test_failed_lookup_returns_false_and_is_retried() -> None:
    open_router, list_async = _open_router("openai/gpt-5.5")
    list_async.side_effect = [httpx.ConnectError("offline"), list_async.return_value]

    assert await supports_structured_outputs(open_router, "openai/gpt-5.5") is False
    assert await supports_structured_outputs(open_router, "openai/gpt-5.5") is True
    assert list_async.await_count == 2  # the failure was not cached


async def test_empty_lookup_returns_false_and_is_retried() -> None:
    open_router, list_async = _open_router("openai/gpt-5.5")
    list_async.side_effect = [None, list_async.return_value]

    assert await supports_structured_outputs(open_router, "openai/gpt-5.5") is False
    assert await supports_structured_outputs(open_router, "openai/gpt-5.5") is True
    assert list_async.await_count == 2  # the empty answer was not cached
