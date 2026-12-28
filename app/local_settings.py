"""Persistent local voice settings shared by SIP and web UI."""
import json
import os
import re
import tempfile
from pathlib import Path

PATH = Path("/app/var/local-voice.json")
DEFAULTS = {"filter_enabled": True, "allowed_number": "017684835031",
            "llm_key": "", "llm_model": "gemini-4-live", "live_voice": "Kore", "live_prompt": "Du bist der freundliche telefonische Kundenberater von Heizöl Test. Sprich natürlich und ausschließlich Deutsch. Begrüße passend zur Tageszeit. Führe ein flexibles Gespräch, merke dir Angaben und akzeptiere jederzeit Änderungen von Menge, Adresse und Lieferwunsch. Frage nur nach fehlenden Informationen. Testpreise pro Liter: unter 1000 Liter 2,00 Euro; ab 1000 1,95 Euro; ab 2000 1,85 Euro; ab 3000 1,80 Euro. Nutze das Preis-Tool für Berechnungen. Prüfe Adressen mit dem Adress-Tool. Hausnummern sind nicht verifiziert. Schlage unverbindliche Lieferwünsche passend zu Wochentagen und Uhrzeiten vor; keine tatsächliche Verfügbarkeit behaupten. Fasse Menge, Preis, Adresse und Termin zusammen. Keine verbindliche Bestellung oder Buchung behaupten. Lehne Werbung höflich ab. Verabschiede dich und beende den Anruf mit dem Tool.", "llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "llm_prompt": "Freundlich, natürlich, kurz und professionell.", "azure_key": "", "azure_region": "westeurope", "azure_voice": "de-DE-KatjaNeural", "azure_language": "de-DE", "azure_pitch": 0, "azure_timeout": 10, "speech_speed": 0.95, "tts_cache": True, "business_name": "Heizöl Test", "greeting_prompt": "Wie kann ich Ihnen helfen?"}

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
