from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .messages import MessageInput, runtime_message_store
from .gp_client import gp_call, GPUnavailable
from .agent_features import price
from .local_settings import load as load_voice

TOOLS = [
    {"name": "get_status", "description": "Get SIP registration and current call state", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "make_call", "description": "Start an outbound call", "inputSchema": {"type": "object", "properties": {"number": {"type": "string"}, "call_brief": {"type": ["string", "null"], "description": "CALL BRIEF — what the agent should say/ask on this call (the objective provided for this call)"}, "text": {"type": ["string", "null"], "description": "Deprecated alias for call_brief"}}, "required": ["number"]}},
    {"name": "hangup_call", "description": "Hang up the active call", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "say", "description": "Speak text into the active call", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "steer", "description": "Change the agent's instructions/tone or speaking speed mid-call", "inputSchema": {"type": "object", "properties": {"instructions": {"type": "string"}, "speed": {"type": "number", "minimum": 0.25, "maximum": 4.0}}}},
    {"name": "get_transcript", "description": "Get recent transcript messages", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "save_message", "description": "Save a caller-confirmed household message", "inputSchema": {"type": "object", "properties": {"recipient": {"type": "string", "enum": ["monsieur_mounier", "madame_astride"]}, "caller_name": {"type": "string"}, "message": {"type": "string"}, "callback_number": {"type": ["string", "null"]}, "language": {"type": "string", "enum": ["fr"]}, "confirmed_by_caller": {"type": "boolean"}}, "required": ["recipient", "caller_name", "message", "callback_number", "language", "confirmed_by_caller"]}},
]


GP_TOOLS = [
    {"name":"find_customer","description":"Search for an existing business partner by normalized incoming phone number; if no match, use their spoken first/last name or company name. Returns candidate IDs only, NOT verified identities. Never guess on ambiguous matches.","inputSchema":{"type":"object","properties":{"phone":{"type":["string","null"],"description":"Incoming caller ID / contact phone, if available."},"name":{"type":["string","null"],"description":"Spoken customer or company name, fallback when number is absent/unknown."}}}},
    {"name":"confirm_customer","description":"Verify the selected partner using spoken name AND stored phone number or postcode before reading stored addresses or saving data. Returns an opaque verification_token. Never speak or expose it to the caller.","inputSchema":{"type":"object","properties":{"customer_id":{"type":"string"},"name":{"type":"string"},"phone":{"type":["string","null"]},"postal_code":{"type":["string","null"]}},"required":["customer_id","name"]}},
    {"name":"create_customer","description":"With explicit spoken consent, create a GP of role Sonstige in inertia_dev, with person first/last name OR company name, telephone number and full delivery address. Returns verified customer and token; never create duplicates.","inputSchema":{"type":"object","properties":{"first_name":{"type":["string","null"]},"last_name":{"type":["string","null"]},"company":{"type":["string","null"]},"phone":{"type":"string"},"street":{"type":"string"},"house_number":{"type":"string"},"postal_code":{"type":"string"},"city":{"type":"string"},"confirmed_by_caller":{"type":"boolean"}},"required":["phone","street","house_number","postal_code","city","confirmed_by_caller"]}},
    {"name":"save_order_note","description":"After explicit final order consent and successful customer verification, append a nonbinding oil order request to GP notes. Server computes price from configured litre tiers. Idempotency request_id UUID must be stable across retries. Do NOT report success unless saved=true.","inputSchema":{"type":"object","properties":{"customer_id":{"type":"string"},"verification_token":{"type":"string"},"request_id":{"type":"string","description":"UUID, stable for retries."},"liters":{"type":"integer","minimum":1,"maximum":100000},"delivery_address":{"type":"string"},"delivery_window":{"type":"string"},"urgent":{"type":"boolean"},"callback_requested":{"type":"boolean"},"callback_number":{"type":["string","null"]},"notes":{"type":["string","null"]},"confirmed_by_caller":{"type":"boolean"}},"required":["customer_id","verification_token","request_id","liters","delivery_address","delivery_window","urgent","callback_requested","confirmed_by_caller"]}},
]
TOOLS.extend(GP_TOOLS)


class ToolCall(BaseModel):
    tool: str | None = None
    name: str | None = None
    arguments: dict = Field(default_factory=dict)


def status_result(runtime) -> dict:
    active = runtime.calls.active
    recent = active or (runtime.calls.history[-1] if runtime.calls.history else None)
    return {"sip_registered": bool(runtime.sip and runtime.sip.registered), "call_state": recent.state if recent else "idle", "active_call": active.public() if active else None, "last_call": recent.public() if recent else None}


def create_mcp_app(runtime) -> FastAPI:
    app = FastAPI(title="Agent-SIP MCP", version="0.1.0")

    async def authorize(authorization: str | None = Header(default=None)):
        token = runtime.config.mcp.auth_token
        if len(token) < 32 or authorization != f"Bearer {token}":
            raise HTTPException(401, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})

    @app.get("/status", dependencies=[Depends(authorize)])
    async def status(): return status_result(runtime)

    @app.get("/tools", dependencies=[Depends(authorize)])
    async def tools(): return {"tools": TOOLS}

    @app.post("/call", dependencies=[Depends(authorize)])
    async def call(body: ToolCall):
        args = body.arguments
        tool_name = body.tool or body.name
        try:
            if tool_name == "get_status": result = status_result(runtime)
            elif tool_name == "make_call":
                number = str(args.get("number", "")).strip()
                if not number: raise ValueError("number is required")
                call_brief = args.get("call_brief") if "call_brief" in args else args.get("text")
                result = (await runtime.calls.make_call(number, call_brief)).public()
            elif tool_name == "hangup_call": await runtime.calls.hangup(); result = {"ok": True}
            elif tool_name == "say":
                value = str(args.get("text", "")).strip()
                if not value: raise ValueError("text is required")
                await runtime.calls.say(value); result = {"ok": True}
            elif tool_name == "steer":
                value = str(args.get("instructions", "")).strip() or None
                speed = args.get("speed")
                if value is None and speed is None: raise ValueError("instructions or speed is required")
                if speed is None: await runtime.calls.steer(value)
                else: await runtime.calls.steer(value, speed)
                result = {"ok": True}
            elif tool_name == "get_transcript": result = {"messages": runtime.calls.transcript()}
            elif tool_name in {"find_customer", "confirm_customer", "create_customer"}:
                result = await gp_call(tool_name, args)
            elif tool_name == "save_order_note":
                quote = price(load_voice(), int(args["liters"]))
                from decimal import Decimal
                price_eur = str(Decimal(quote["total"]).quantize(Decimal("0.01")))
                result = await gp_call("save_order_note", {**args, "total_price_eur": price_eur})
            elif tool_name == "save_message":
                result = runtime_message_store(runtime).save(MessageInput.model_validate(args))
            else: raise HTTPException(404, f"unknown tool: {tool_name}")
            return {"ok": True, "result": result}
        except ValueError as exc: raise HTTPException(422, str(exc)) from exc
        except GPUnavailable as exc: raise HTTPException(503, str(exc)) from exc
        except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc

    return app
