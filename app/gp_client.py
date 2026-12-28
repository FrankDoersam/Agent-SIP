"""Authenticated, timeout-bounded client for inertia_dev business partners.

No caller data is written to logs. Credentials live in environment variables,
never in the repository or the speech model's tool arguments.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

PATHS = {
    "find_customer": "customers/lookup",
    "confirm_customer": "customers/verify",
    "create_customer": "customers",
    "save_order_note": "orders/note",
}


class GPUnavailable(RuntimeError):
    """The ERP bridge is not configured or could not complete its request."""


async def gp_call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    url = os.environ.get("VOICEPILOT_GP_API_URL", "").rstrip("/")
    token = os.environ.get("VOICEPILOT_GP_TOKEN", "")
    if not url or len(token) < 32 or not url.startswith(("https://", "http://")):
        raise GPUnavailable("GP-Anbindung nicht konfiguriert: API-URL und Token in der Serverumgebung hinterlegen.")
    if tool not in PATHS:
        raise ValueError("Unbekanntes GP-Tool")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0, connect=5.0), follow_redirects=False) as client:
            response = await client.post(
                url + "/" + PATHS[tool],
                json=arguments,
                headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
            )
        if response.status_code == 401:
            raise GPUnavailable("GP-Zugriff verweigert: Integrationstoken prüfen.")
        if response.status_code == 429:
            raise GPUnavailable("GP-Schnittstelle vorübergehend ausgelastet.")
        if response.status_code in (409, 422):
            try:
                payload = response.json()
                errors = payload.get("errors", {})
                message = "; ".join(
                    str(value[0]) for value in errors.values() if isinstance(value, list) and value
                ) or str(payload.get("message", "GP-Daten nicht bestätigt"))
            except (ValueError, AttributeError, TypeError):
                message = "GP-Eingabe konnte nicht bestätigt werden."
            return {"status": "validation_error", "message": message}
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise GPUnavailable("Unerwartete GP-Antwort.")
        return payload
    except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
        raise GPUnavailable("GP-Schnittstelle derzeit nicht erreichbar; nichts wurde bestätigt.") from exc
