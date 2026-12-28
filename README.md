# Agent-SIP

Google Gemini Live telephone assistant for SIP / FRITZ!Box.

## Docker
Use the published image ghcr.io/frankdoersam/agent-sip:latest with host networking and a persistent /app/var volume. Configure SIP and web authentication in the admin settings. Open the Agent tab to enter the Google API key, Live model ID, voice and system prompt. The model must be available in your Google project.

Native audio is streamed to Google. Static price and OpenPLZ tools require no external MCP server. Prices and delivery suggestions are nonbinding. House numbers are not verified. No actual order booking is implemented. Use fictional customer data for development.

Existing call records and configuration volumes are not deleted by an image update. Saving Google settings removes obsolete local voice configuration fields. Old model and audio cache directories can be removed separately after verifying their contents.

## License
See LICENSE.
