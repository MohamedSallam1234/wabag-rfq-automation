"""Tests for the FastAPI lifespan wiring (OpenRouter + Supabase storage)."""

from unittest.mock import AsyncMock, MagicMock, patch

from app import main
from app.agents.llm.router import LLMRouter
from app.core.config import get_settings
from app.services.compliance.llm import load_tcm_prompt, load_tcm_schema


async def test_lifespan_sets_and_closes_storage() -> None:
    fake_supabase = MagicMock()
    fake_supabase.storage.session.aclose = AsyncMock()

    open_router_cm = MagicMock()
    open_router_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    open_router_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch.object(main, "OpenRouter", return_value=open_router_cm),
        patch.object(main, "build_router", return_value=MagicMock()),
        patch.object(main, "create_supabase_client", AsyncMock(return_value=fake_supabase)),
    ):
        async with main.lifespan(main.app):
            assert main.app.state.storage is fake_supabase.storage

    fake_supabase.storage.session.aclose.assert_awaited_once()


async def test_lifespan_builds_tcm_router_with_the_tcm_prompt() -> None:
    fake_supabase = MagicMock()
    fake_supabase.storage.session.aclose = AsyncMock()
    open_router_cm = MagicMock()
    open_router_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    open_router_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch.object(main, "OpenRouter", return_value=open_router_cm),
        patch.object(main, "build_router", return_value=MagicMock()),
        patch.object(main, "create_supabase_client", AsyncMock(return_value=fake_supabase)),
    ):
        async with main.lifespan(main.app):
            tcm_router = main.app.state.tcm_router
            assert isinstance(tcm_router, LLMRouter)
            assert tcm_router is not main.app.state.llm_router

    primary = tcm_router._primary
    assert primary._rules == [load_tcm_prompt()]  # the TCM prompt replaces the F-04 rules
    assert primary._reasoning_effort == get_settings().TCM_REASONING_EFFORT
    assert "TECHNICAL COMPLIANCE MATRIX EVALUATOR" in primary._rules[0]
    for client in (primary, tcm_router._fallback):
        assert client._json_schema == load_tcm_schema()  # enforced where the model supports it
        assert client._structured_output == get_settings().TCM_STRUCTURED_OUTPUT
