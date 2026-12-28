# Agent-SIP

Google Gemini Live telephone assistant for SIP / FRITZ!Box.

## Docker
Use the published image ghcr.io/frankdoersam/agent-sip:latest with host networking and a persistent /app/var volume. Configure SIP and web authentication in the admin settings. Open the Agent tab to enter the Google API key, Live model ID, voice and system prompt. The model must be available in your Google project.

Native audio is streamed to Google. Static price and OpenPLZ tools require no external MCP server. Prices and delivery suggestions are nonbinding. House numbers are not verified. No actual order booking is implemented. Use fictional customer data for development.

Existing call records and configuration volumes are not deleted by an image update. Saving Google settings removes obsolete local voice configuration fields. Old model and audio cache directories can be removed separately after verifying their contents.

## License
See LICENSE.

## VoicePilot GP / inertia_dev
The Laravel app exposes authenticated endpoints at `https://<inertia-host>/api/voicepilot/` (customers/lookup, customers/verify, customers, orders/note). Configure `VOICEPILOT_BRIDGE_TOKEN` on inertia_dev and the **same 32+ character secret** as `VOICEPILOT_GP_TOKEN` in Agent-SIP. Configure `VOICEPILOT_GP_API_URL=https://<inertia-host>/api/voicepilot` on Agent-SIP. Never commit tokens. For local testing, use a reachable HTTPS proxy or an explicitly trusted private network.

Agent-SIP's own tool-control API is `http://<agent-sip-host>:8766/tools` and `POST /call`. Its independent bearer token is `MCP_AUTH_TOKEN` (see Settings → MCP); it is not the ERP token. The control endpoints are an HTTP tool API; `app.mcp_bridge` provides a standard MCP stdio bridge for MCP clients. Only expose the control port behind a trusted network/firewall.

The GP integration identifies customers by phone or name, verifies name plus phone/postcode, creates new partners with role `other` and full addresses, and stores **unconfirmed order requests as timestamped, idempotent GP notes** after caller consent. This does not create a binding OilOrder or confirm delivery availability. If the GP API is unavailable, no successful save may be claimed.

On first start, Agent-SIP generates a **persistent random MCP bearer token** in its private `var/config.json` if none is configured. Retrieve it in authenticated VoicePilot → Settings → MCP; do not copy it into source control. `MCP_PORT` defaults to **8766** and the host must be reachable (the Docker Compose example binds `0.0.0.0`). The independent Laravel bridge uses the separately configured `VOICEPILOT_GP_TOKEN`. Set `AGENT_VOICE_MODE=local` for Gemini Live; Docker Compose now defaults to this mode.
