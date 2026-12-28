"""Contract checks for the GP client and local Gemini tool wiring."""
import asyncio
import uuid
from unittest.mock import AsyncMock

import httpx
import pytest

from app import gp_client
from app.agent_features import slots
from app.prompts.heizoel_fischer import DEFAULT_HEIZOEL_PROMPT


@pytest.mark.asyncio
async def test_gp_client_requires_configured_secret(monkeypatch):
    monkeypatch.delenv("VOICEPILOT_GP_API_URL", raising=False)
    monkeypatch.delenv("VOICEPILOT_GP_TOKEN", raising=False)
    with pytest.raises(gp_client.GPUnavailable):
        await gp_client.gp_call("find_customer", {"phone": "01701234567"})


@pytest.mark.asyncio
async def test_gp_client_posts_with_bearer_and_no_credentials_in_body(monkeypatch):
    token = "T" * 48
    monkeypatch.setenv("VOICEPILOT_GP_API_URL", "https://gp.example.test/api/voicepilot")
    monkeypatch.setenv("VOICEPILOT_GP_TOKEN", token)
    observed = {}

    def handler(request):
        observed["url"] = str(request.url)
        observed["authorization"] = request.headers.get("authorization")
        observed["body"] = request.content.decode()
        return httpx.Response(200, json={"status": "not_found", "customers": []})

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return original(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr(gp_client.httpx, "AsyncClient", fake_client)
    response = await gp_client.gp_call("find_customer", {"phone": "01701234567"})
    assert response["status"] == "not_found"
    assert observed["url"].endswith("/api/voicepilot/customers/lookup")
    assert observed["authorization"] == "Bearer " + token
    assert token not in observed["body"]


def test_prompt_mentions_customer_verification_and_safe_writes():
    for tool in ("find_customer", "confirm_customer", "create_customer", "save_order_note", "end_call"):
        assert tool in DEFAULT_HEIZOEL_PROMPT


def test_delivery_suggestions_are_nonbinding_and_future():
    cfg = {"opening":"07:00","closing":"17:00","days":[0,1,2,3,4],"holiday_dates":""}
    results = slots(cfg)["suggestions"]
    assert results
    assert all(r["available"] is None for r in results)
