"""Disconnects during a silent upstream wait must reclaim its pending reader."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from unittest.mock import AsyncMock, MagicMock

import pytest

from aistudio_api.api.schemas import GeminiGenerateContentRequest
from aistudio_api.application import api_service_gemini as api
from aistudio_api.infrastructure.gateway.client import AIStudioClient, PreparedRequest
from aistudio_api.infrastructure.gateway.session import SessionContext


@pytest.mark.asyncio
async def test_disconnect_during_keepalive_cancels_upstream_reader(monkeypatch):
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def upstream(**_kwargs):
        try:
            entered.set()
            await asyncio.Event().wait()
            yield ("body", "unreachable")
        finally:
            closed.set()

    original_keepalive = api._iter_events_with_keepalive
    monkeypatch.setattr(
        api,
        "_iter_events_with_keepalive",
        lambda events: original_keepalive(events, interval=0.01),
    )
    monkeypatch.setattr(
        api, "ensure_active_account", AsyncMock(return_value=SessionContext())
    )
    monkeypatch.setattr(api, "_request_account", lambda _ctx: (None, None))
    monkeypatch.setattr(
        api,
        "_prepare_content_request",
        AsyncMock(
            return_value=PreparedRequest(
                url="https://example.test", headers={}, body="{}"
            )
        ),
    )
    client = MagicMock(spec=AIStudioClient)
    client.stream_generate_content = upstream
    request = GeminiGenerateContentRequest.model_validate(
        {
            "contents": [{"role": "user", "parts": [{"text": "fixture"}]}],
        }
    )
    response = api._build_gemini_streaming_response(
        client=client,
        req=request,
        model_path="gemini-2.5-flash",
    )
    body = response.body_iterator
    assert isinstance(body, AsyncGenerator)
    try:
        assert await asyncio.wait_for(anext(body), timeout=1) == ": keepalive\n\n"
        assert entered.is_set()
        await body.aclose()
        assert closed.is_set()
    finally:
        await body.aclose()


@pytest.mark.asyncio
async def test_upstream_timeout_is_not_swallowed_as_keepalive():
    async def upstream():
        raise TimeoutError("fixture upstream timeout")
        yield ("body", "unreachable")

    async with (
        aclosing(upstream()) as events,
        aclosing(api._iter_events_with_keepalive(events, interval=1)) as timed,
    ):
        with pytest.raises(TimeoutError, match="fixture upstream timeout"):
            await anext(timed)
