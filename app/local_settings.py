"""Persistent local voice settings shared by SIP and web UI."""
import json
import os
import re
import tempfile
from .prompts.heizoel_fischer import DEFAULT_HEIZOEL_PROMPT, DEFAULT_HEIZOEL_STYLE
from pathlib import Path

PATH = Path("/app/var/local-voice.json")
DEFAULTS = {"filter_enabled": False, "allowed_number": "",
            "llm_key": "", "llm_model": "gemini-4-live", "live_voice": "Kore", "live_prompt": DEFAULT_HEIZOEL_PROMPT}

DEFAULTS["allowed_numbers"] = []
DEFAULTS["block_anonymous"] = True
DEFAULTS.update({"style":DEFAULT_HEIZOEL_STYLE,"answer_length":"Kurz","humor":15,"sales":35,"knowledge":"","prices":["2.00","1.95","1.85","1.80"],"opening":"07:00","closing":"17:00","days":[0,1,2,3,4],"holiday_dates":"","handoff_number":""})

def normalize(number):
    n = re.sub(r"[\s().-]", "", number)
    if n.startswith("+49"):
        n = "0" + n[3:]
    elif n.startswith("0049"):
        n = "0" + n[4:]
    return n

def load():
    stored = json.loads(PATH.read_text()) if PATH.exists() else {}
    cfg = {key: stored.get(key, default) for key, default in DEFAULTS.items()}
    if str(cfg["live_prompt"]).startswith("Du bist der freundliche telefonische Kundenberater von Heizöl Test."):
        cfg["live_prompt"] = DEFAULT_HEIZOEL_PROMPT
    if "allowed_numbers" not in stored:
        cfg["allowed_numbers"] = [cfg["allowed_number"]] if cfg["allowed_number"] else []
    return cfg

def allowed(number, anonymous=False):
    cfg = load()
    if anonymous or not normalize(number).isdigit():
        return not cfg["block_anonymous"]
    return not cfg["filter_enabled"] or (normalize(number).isdigit() and normalize(number) in {normalize(n) for n in cfg["allowed_numbers"]})

def save(values):
    cfg = load()
    cfg.update(values)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=PATH.parent, delete=False, encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        tmp = Path(f.name)
    tmp.chmod(0o600)
    tmp.replace(PATH)

