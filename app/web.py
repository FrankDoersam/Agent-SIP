from __future__ import annotations

import hashlib
import hmac
import logging
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .calls import SIPTransportNotReadyError
from .config import AppConfig
from .messages import MessageInput, runtime_message_store
from .prompts.heizoel_fischer import DEFAULT_HEIZOEL_PROMPT, DEFAULT_HEIZOEL_STYLE


log = logging.getLogger(__name__)
AMBIENT_DIR = Path(__file__).parent.parent / "assets" / "ambient"


class CallBody(BaseModel):
    number: str
    call_brief: str | None = None
    text: str | None = None


class SayBody(BaseModel):
    text: str


class SteerBody(BaseModel):
    instructions: str | None = None
    speed: float | None = None


class LocalVoiceBody(BaseModel):
    filter_enabled: bool
    block_anonymous: bool = True
    allowed_number: str = ""
    allowed_numbers: list[str] | None = None
    llm_key: str = "********"
    llm_model: str = "gemini-4-live"
    live_voice: str = "Kore"
    live_prompt: str = DEFAULT_HEIZOEL_PROMPT

    style: str = DEFAULT_HEIZOEL_STYLE
    answer_length: str = "Kurz"
    humor: int = 15
    sales: int = 35
    knowledge: str = ""
    prices: list[str] = ["2.00","1.95","1.85","1.80"]
    opening: str = "07:00"
    closing: str = "17:00"
    days: list[int] = [0,1,2,3,4]
    holiday_dates: str = ""
    handoff_number: str = ""

class GPSettingsBody(BaseModel):
    url: str
    token: str = "********"


class LoginBody(BaseModel):
    username: str
    password: str


COOKIE_NAME = "agent_sip_session"
SESSION_SECONDS = 60 * 60 * 24 * 7


def _secret(config) -> bytes:
    return hashlib.sha256((config.web.password + config.web.username).encode()).digest()


def _session_token(config, expires: int) -> str:
    message = f"{config.web.username}:{expires}"
    signature = hmac.new(_secret(config), message.encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{signature}"


def _authenticated(request: Request, config) -> bool:
    if not config.web.enabled:
        return True
    try:
        expires_text, signature = request.cookies.get(COOKIE_NAME, "").split(".", 1)
        expires = int(expires_text)
    except (ValueError, TypeError):
        return False
    expected = _session_token(config, expires).split(".", 1)[1]
    return expires >= int(time.time()) and hmac.compare_digest(signature, expected)


def create_app(runtime) -> FastAPI:
    app = FastAPI(title="Agent-SIP", version="0.1.0")
    app.state.runtime = runtime

    @app.middleware("http")
    async def require_web_auth(request: Request, call_next):
        if request.url.path in {"/login", "/api/login"} or _authenticated(request, runtime.config):
            return await call_next(request)
        if request.url.path == "/":
            return RedirectResponse("/login", status_code=303)
        return JSONResponse(status_code=401, content={"detail": "Not authenticated"})

    @app.get("/login")
    async def login_page():
        return FileResponse(Path(__file__).parent.parent / "static" / "login.html")

    @app.post("/api/login")
    async def login(body: LoginBody):
        config = runtime.config
        valid = hmac.compare_digest(body.username.encode(), config.web.username.encode()) and hmac.compare_digest(body.password.encode(), config.web.password.encode())
        if not valid:
            raise HTTPException(401, "Invalid username or password")
        expires = int(time.time()) + SESSION_SECONDS
        response = JSONResponse({"ok": True})
        response.set_cookie(COOKIE_NAME, _session_token(config, expires), max_age=SESSION_SECONDS, httponly=True, samesite="strict")
        return response

    @app.post("/api/logout")
    async def logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE_NAME)
        return response

    @app.get("/")
    async def index():
        return FileResponse(Path(__file__).parent.parent / "static" / "index.html")

    @app.get("/api/status")
    async def status():
        active = runtime.calls.active
        recent = active or (runtime.calls.history[-1] if runtime.calls.history else None)
        voice_status = getattr(runtime, "voice_status", None)
        voice = voice_status.public() if voice_status else {"configured": bool(runtime.config.voice.api_key), "connected": False, "last_error": None, "last_check": None}
        rtp = getattr(runtime.sip, "rtp", None)
        audio_quality = rtp.audio_quality() if callable(getattr(rtp, "audio_quality", None)) else None
        return {"sip_registered": runtime.sip.registered if runtime.sip else False, "voice": voice, "audio_quality": audio_quality, "call_state": recent.state if recent else "idle", "active_call": active.public() if active else None, "last_call": recent.public() if recent else None, "agent": {"name": runtime.config.agent.name, "caller_id": runtime.config.agent.caller_id}, "logs": list(runtime.logs)[-80:]}

    @app.get("/api/config")
    async def get_config(): return runtime.config.to_dict()

    @app.put("/api/config")
    async def put_config(request: Request):
        try:
            data = await request.json()
            current = runtime.config.to_dict()
            for section in ("sip", "voice", "agent", "mcp", "ambient", "web"):
                incoming = data.get(section, {})
                for key, value in incoming.items():
                    if value != "********": current[section][key] = value
            cfg = AppConfig.from_dict(current)
            runtime.store.save(cfg)
            await runtime.restart(cfg)
            return {"ok": True}
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/gp-settings")
    async def get_gp_settings():
        from .gp_client import gp_settings
        cfg = gp_settings()
        return {"url": cfg["url"], "token": "********" if cfg["token"] else "",
                "configured": bool(cfg["url"] and len(cfg["token"]) >= 32)}

    @app.put("/api/gp-settings")
    async def put_gp_settings(body: GPSettingsBody):
        from .gp_client import save_gp_settings
        try:
            save_gp_settings(body.url, body.token)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/gp-settings/test")
    async def test_gp_settings():
        from .gp_client import gp_call, GPUnavailable
        try:
            # Empty lookup deliberately triggers validation without reading customer data.
            result = await gp_call("find_customer", {})
            if result.get("status") != "validation_error":
                return {"ok": False, "message": "Unerwartete Antwort der GP-Schnittstelle."}
            return {"ok": True, "message": "GP-Schnittstelle erreichbar; Authentifizierung erfolgreich."}
        except GPUnavailable as exc:
            return {"ok": False, "message": str(exc)}

    @app.get("/api/local-voice")
    async def get_local_voice():
        from .local_settings import load, DEFAULTS
        cfg = load()
        return {**{key: cfg[key] for key in DEFAULTS if key != "llm_key"}, "llm_key": "********" if cfg["llm_key"] else ""}

    @app.get("/api/local-voice/default-prompt")
    async def get_default_prompt():
        return {"live_prompt": DEFAULT_HEIZOEL_PROMPT, "style": DEFAULT_HEIZOEL_STYLE, "answer_length": "Kurz"}

    @app.put("/api/local-voice")
    async def put_local_voice(body: LocalVoiceBody):
        from .local_settings import save, normalize
        numbers = body.allowed_numbers if body.allowed_numbers is not None else ([body.allowed_number] if body.allowed_number else [])
        if len(numbers) > 500 or any(not normalize(n).isdigit() for n in numbers):
            raise HTTPException(422, "Ungültige Rufnummer in der Whitelist")
        if not body.llm_model.strip() or not body.live_voice.strip() or not body.live_prompt.strip():
            raise HTTPException(422, "Google model, voice and system prompt required")
        from .agent_features import validate
        try:
            validate(body.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        values = body.model_dump()
        values["allowed_numbers"] = list(dict.fromkeys(normalize(n) for n in numbers))
        if values["llm_key"] == "********":
            values.pop("llm_key")
        save(values)
        return {"ok": True}

    @app.get("/api/ambient/files")
    async def ambient_files():
        return {"files": sorted(path.name for path in AMBIENT_DIR.glob("*.wav") if path.is_file())}

    @app.post("/api/call")
    async def call(body: CallBody):
        if not body.number.strip(): raise HTTPException(422, "number is required")
        try:
            call_brief = body.call_brief if body.call_brief is not None else body.text
            return (await runtime.calls.make_call(body.number.strip(), call_brief)).public()
        except SIPTransportNotReadyError as exc:
            log.warning("Outbound call rejected: %s", exc)
            return JSONResponse(status_code=503, content={"ok": False, "error": str(exc)})
        except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc

    @app.post("/api/hangup")
    async def hangup(): await runtime.calls.hangup(); return {"ok": True}

    @app.post("/api/say")
    async def say(body: SayBody):
        if not body.text.strip(): raise HTTPException(422, "text is required")
        try: await runtime.calls.say(body.text); return {"ok": True}
        except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc

    @app.post("/api/steer")
    async def steer(body: SteerBody):
        instructions = body.instructions.strip() if body.instructions else None
        if instructions is None and body.speed is None: raise HTTPException(422, "instructions or speed is required")
        try:
            if body.speed is None: await runtime.calls.steer(instructions)
            else: await runtime.calls.steer(instructions, body.speed)
            return {"ok": True}
        except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc
        except ValueError as exc: raise HTTPException(422, str(exc)) from exc

    @app.get("/api/call-logs")
    async def call_logs():
        from .call_log import entries
        return {"calls": entries()}

    @app.get("/api/call-logs/{ident}")
    async def call_log(ident: str):
        from .call_log import read
        data = read(ident)
        if data is None:
            raise HTTPException(404, "Gespräch nicht gefunden")
        return data

    @app.get("/api/transcript")
    async def transcript(): return {"messages": runtime.calls.transcript()}

    @app.post("/api/messages")
    async def save_message(body: MessageInput):
        return runtime_message_store(runtime).save(body)

    @app.get("/api/messages")
    async def list_messages():
        return {"messages": runtime_message_store(runtime).list()}

    @app.post("/api/restart")
    async def restart(): await runtime.restart(runtime.config); return {"ok": True}

    return app
