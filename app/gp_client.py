"""Authenticated, timeout-bounded client for inertia_dev business partners.

No caller data is written to logs. Credentials live in environment variables,
never in the repository or the speech model's tool arguments.
"""
from __future__ import annotations

import os
import json
import tempfile
from pathlib import Path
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


GP_SETTINGS = Path("/app/var/gp-settings.json")


def gp_settings():
    stored = json.loads(GP_SETTINGS.read_text()) if GP_SETTINGS.exists() else {}
    return {
        "url": stored.get("url", os.environ.get("VOICEPILOT_GP_API_URL", "")).rstrip("/"),
        "token": stored.get("token", os.environ.get("VOICEPILOT_GP_TOKEN", "")),
    }


def save_gp_settings(url, token):
    from urllib.parse import urlsplit
    url = url.strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Gültige HTTP(S)-API-URL ohne Zugangsdaten erforderlich.")
    if token == "********":
        token = gp_settings()["token"]
    if len(token) < 32 or any(c.isspace() for c in token):
        raise ValueError("Integrationstoken muss mindestens 32 Zeichen ohne Leerzeichen enthalten.")
    GP_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=GP_SETTINGS.parent, delete=False, encoding="utf-8") as f:
        json.dump({"url": url, "token": token}, f)
        tmp = Path(f.name)
    tmp.chmod(0o600)
    tmp.replace(GP_SETTINGS)


async def gp_call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    settings = gp_settings()
    url, token = settings["url"], settings["token"]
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
    except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError, ValueError) as exc:
        raise GPUnavailable("GP-Schnittstelle derzeit nicht erreichbar; nichts wurde bestätigt.") from exc
