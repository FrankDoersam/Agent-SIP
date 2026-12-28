"""Persistent local voice settings shared by SIP and web UI."""
import json
import os
import re
import tempfile
from pathlib import Path

PATH = Path("/app/var/local-voice.json")
DEFAULTS = {"filter_enabled": True, "allowed_number": "017684835031",
            "llm_key": "", "llm_model": "gemini-3.5-flash-lite", "llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "llm_prompt": "Freundlich, natürlich, kurz und professionell.", "azure_key": "", "azure_region": "westeurope", "azure_voice": "de-DE-KatjaNeural", "azure_language": "de-DE", "azure_pitch": 0, "azure_timeout": 10, "speech_speed": 0.95, "tts_cache": True, "business_name": "Heizöl Test", "greeting_prompt": "Wie kann ich Ihnen helfen?"}

def normalize(number):
    n = re.sub(r"[\s().-]", "", number)
    if n.startswith("+49"):
        n = "0" + n[3:]
    elif n.startswith("0049"):
        n = "0" + n[4:]
    return n

def load():
    return {**DEFAULTS, **(json.loads(PATH.read_text()) if PATH.exists() else {})}

def allowed(number):
    cfg = load()
    return not cfg["filter_enabled"] or normalize(number) == normalize(cfg["allowed_number"])

def save(values):
    cfg = load()
    cfg.update(values)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=PATH.parent, delete=False, encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        tmp = Path(f.name)
    tmp.chmod(0o600)
    tmp.replace(PATH)


def license_accepted():
    return os.getenv("AGENT_XTTS_LICENSE_ACCEPTED") == "1" or load().get("xtts_license_accepted") is True
