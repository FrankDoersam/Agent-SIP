"""Deterministic German heating oil order intake."""
import re
import json
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
from .local_tts import money, number

def greeting(cfg=None):
    cfg = cfg or {}
    hour = datetime.now(ZoneInfo("Europe/Berlin")).hour
    salutation = "Guten Morgen" if hour < 11 else "Guten Tag" if hour < 18 else "Guten Abend"
    return salutation + " bei " + cfg.get("business_name", "Heizöl Test") + ". " + cfg.get("greeting_prompt", "Wie kann ich Ihnen helfen?")

def quantity(text):
    t = text.lower()
    m = re.search(r"\b(\d[\d.]*)\s*(?:liter|$)", t)
    if m:
        return int(m.group(1).replace(".", ""))
    compact = re.sub(r"\s+", "", t)
    for n in range(100000, 0, -1000):
        if number(n) in compact:
            return n
    if "tausend" in compact:
        return 1000
    if "fünfhundert" in compact:
        return 500
    return 0

def yes(t):
    return bool(re.search(r"\b(ja|genau|richtig|bestätige|einverstanden|gerne|stimmt|okay|bestellen)\b", t)) and not bool(re.search(r"\b(nein|nicht)\b", t))

class OrderFlow:
    def __init__(self, cfg, directory="/app/var/orders"):
        self.cfg, self.directory = cfg, Path(directory)
        self.stage = "start"
        self.order = {}

    def reply(self, text):
        t = text.lower().strip()
        if re.search(r"\b(abbrechen|stornieren)\b", t):
            return "In Ordnung, ich nehme keinen Bestellwunsch auf. Auf Wiederhören.", True
        if self.stage in ("start", "quantity"):
            if self.stage == "start" and re.search(r"\b(verkaufen|anbieten|werbung)\b", t) and not re.search(r"\b(kaufen|bestellen|brauche)\b", t):
                return self.cfg["decline"], True
            if self.stage == "start" and not re.search(r"heizöl|\böl\b", t):
                return "Geht es um eine Heizölbestellung?", False
            n = quantity(t)
            if not 0 < n <= 100000:
                self.stage = "quantity"
                return "Wie viele Liter Heizöl benötigen Sie?", False
            p = Decimal(self.cfg["prices"][0 if n<1000 else 1 if n<2000 else 2 if n<3000 else 3])
            self.order.update(liters=n, price_per_liter=str(p), total=str(n*p), price_source="configured_test_price")
            self.stage = "accept"
            return f"Für {number(n)} Liter liegt unser unverbindlicher Testpreis bei {money(n*p)} insgesamt. Möchten Sie einen Bestellwunsch aufnehmen lassen?", False
        if self.stage == "accept":
            if re.search(r"\b(nein|nicht)\b", t):
                return "Vielen Dank für Ihre Anfrage. Auf Wiederhören.", True
            if not yes(t):
                return "Möchten Sie zu diesem Richtpreis bestellen?", False
            self.stage = "address"
            return "Sehr gerne. Bitte nennen Sie Straße, Hausnummer, Postleitzahl und Ort.", False
        if self.stage == "address":
            if len(t.split()) < 3:
                return "Bitte nennen Sie die vollständige Lieferadresse noch einmal.", False
            self.order["address"] = text.strip()
            self.stage = "delivery"
            return "Wann möchten Sie die Lieferung erhalten? So schnell wie möglich oder an einem bestimmten Tag?", False
        if self.stage == "delivery":
            if not t:
                return "Welchen Liefertermin wünschen Sie?", False
            self.order["delivery_requested"] = text.strip()
            self.stage = "confirm"
            return f"Ich wiederhole: {number(self.order['liters'])} Liter Heizöl, unverbindlich {money(Decimal(self.order['total']))}, Lieferadresse {self.order['address']}, Lieferwunsch {text}. Sind alle Angaben richtig?", False
        if self.stage == "confirm":
            if re.search(r"\b(nein|nicht|falsch)\b", t):
                self.stage = "address"
                return "Bitte nennen Sie die richtige Lieferadresse. Danach frage ich erneut nach dem Termin.", False
            if not yes(t):
                return "Sind die Angaben richtig? Bitte sagen Sie ja oder nein.", False
            self.directory.mkdir(parents=True, exist_ok=True)
            record = dict(self.order, status="requested", created_at=datetime.now(ZoneInfo("Europe/Berlin")).isoformat())
            with (self.directory / (uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
            self.stage = "done"
            return "Vielen Dank. Ihr Bestellwunsch wurde aufgenommen. Preis und Liefertermin müssen noch durch einen Mitarbeiter bestätigt werden. Auf Wiederhören.", True
        return "Vielen Dank. Auf Wiederhören.", True
