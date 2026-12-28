"""Persistent local voice settings shared by SIP and web UI."""
import json
import os
import re
import tempfile
from pathlib import Path

PATH = Path("/app/var/local-voice.json")
DEFAULTS = {"filter_enabled": True, "allowed_number": "017684835031",
            "llm_key": "", "llm_model": "gemini-4-live", "live_voice": "Kore", "live_prompt": "Du bist der freundliche telefonische Kundenberater von Heizöl Test. Sprich natürlich und ausschließlich Deutsch. Begrüße passend zur Tageszeit. Führe ein flexibles Gespräch, merke dir Angaben und akzeptiere jederzeit Änderungen von Menge, Adresse und Lieferwunsch. Frage nur nach fehlenden Informationen. Testpreise pro Liter: unter 1000 Liter 2,00 Euro; ab 1000 1,95 Euro; ab 2000 1,85 Euro; ab 3000 1,80 Euro. Nutze das Preis-Tool für Berechnungen. Prüfe Adressen mit dem Adress-Tool. Hausnummern sind nicht verifiziert. Schlage unverbindliche Lieferwünsche passend zu Wochentagen und Uhrzeiten vor; keine tatsächliche Verfügbarkeit behaupten. Fasse Menge, Preis, Adresse und Termin zusammen. Keine verbindliche Bestellung oder Buchung behaupten. Lehne Werbung höflich ab. Verabschiede dich und beende den Anruf mit dem Tool. Öffnungszeiten und Lieferzeiten: Montag bis Freitag 07:00 bis 17:00 Uhr (Europe/Berlin), Samstag und Sonntag geschlossen. Telefonische Bestellwünsche sind rund um die Uhr möglich. Außerhalb der Geschäftszeiten nenne die nächste reguläre Öffnungszeit. Schlage ausschließlich zukünftige Lieferzeitfenster innerhalb Montag bis Freitag 07:00 bis 17:00 Uhr vor. Berücksichtige alle gewünschten Wochentage und Uhrzeiten, etwa Montag, Mittwoch oder Donnerstag ab 16 Uhr; dann 16 bis 17 Uhr anbieten. Bei schnellstmöglich den nächsten passenden Werktag vorschlagen. Bei Ablehnung Alternativen erfragen und anbieten. Feiertage und tatsächliche Verfügbarkeit sind nicht geprüft; keine verbindlichen Zusagen."}

DEFAULTS["allowed_numbers"] = []
DEFAULTS["block_anonymous"] = True
DEFAULTS.update({"style":"Natürlich","answer_length":"Normal","humor":15,"sales":35,"knowledge":"","prices":["2.00","1.95","1.85","1.80"],"opening":"07:00","closing":"17:00","days":[0,1,2,3,4],"holiday_dates":"","handoff_number":""})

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

