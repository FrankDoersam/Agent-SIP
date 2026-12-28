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
    if re.fullmatch(r"\d[\d.]*", t.strip()):
        return int(t.strip().replace(".", ""))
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

import httpx
from datetime import timedelta

DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]

async def check_address(text):
    match = re.search(r"^(.+?)\s+(\d+[a-zA-Z]?)\s*[, ]*\s*(?:(\d{5})\s*)?(.+?)\s*[.!?]?$", text.strip(), re.I)
    if not match:
        return None
    street, house, postal, city = match.groups()
    city = re.sub(r"^in\s+", "", city, flags=re.I)
    street = re.sub(r"^(?:die |nach |in der )", "", street, flags=re.I)
    params = {"name": street, "locality": city}
    if postal:
        params["postalCode"] = postal
    async with httpx.AsyncClient(timeout=6) as client:
        response = await client.get("https://openplzapi.org/de/Streets", params=params)
        response.raise_for_status()
        rows = response.json()
    matches = {(x["name"], x["postalCode"], x["locality"]) for x in rows if x["name"].casefold() == street.casefold() and x["locality"].casefold() == city.casefold() and (not postal or x["postalCode"] == postal)}
    if len(matches) != 1:
        return None
    s, p, c = matches.pop()
    return f"{s} {house}, {p} {c}"

class OrderFlow:
    def __init__(self, cfg, directory="/app/var/orders"):
        self.cfg, self.directory = cfg, Path(directory)
        self.stage = "start"
        self.order = {}
        self.days = set()
        self.hour = None
        self.proposed = None

    def summary(self):
        return f"Also {number(self.order['liters'])} Liter Heizöl für unverbindlich {money(Decimal(self.order['total']))}, nach {self.order['address']}, Lieferwunsch {self.order['delivery_requested']}. Ist alles richtig?"

    def next_question(self):
        if not self.order.get("address"):
            self.stage = "address"
            return "Wohin dürfen wir liefern? Bitte Straße, Hausnummer und Ort nennen."
        if not self.order.get("delivery_requested"):
            self.stage = "delivery"
            return "Wann passt Ihnen die Lieferung am besten?"
        self.stage = "confirm"
        return self.summary()

    def propose(self, t):
        found = {i for i,d in enumerate(DAYS) if re.search(r"\b(?:"+d.lower()+r"s?|"+d[:2].lower()+r")\b", t)}
        if found:
            self.days = found
        m = re.search(r"(?:ab|nach|um)\s*(\d{1,2})(?::(\d{2}))?\s*(?:uhr)?", t)
        if m and int(m[1]) < 24 and int(m[2] or 0) < 60:
            self.hour = (int(m[1]), int(m[2] or 0))
        now = datetime.now(ZoneInfo("Europe/Berlin"))
        start = now.date()+timedelta(days=1)
        if self.proposed and re.search(r"\b(nein|anderer|später)\b", t):
            start = max(start, self.proposed+timedelta(days=1))
        allowed = self.days or {0,1,2,3,4}
        date = next(start+timedelta(days=i) for i in range(14) if (start+timedelta(days=i)).weekday() in allowed)
        self.proposed = date
        when = f"{DAYS[date.weekday()]}, {date:%d.%m.%Y}"
        if self.hour:
            when += f" ab {self.hour[0]} Uhr" + (f" {self.hour[1]}" if self.hour[1] else "")
        self.order["delivery_requested"] = when
        self.stage = "slot"
        return f"Wäre {when} als unverbindlicher Lieferwunsch passend? Die tatsächliche Verfügbarkeit muss noch bestätigt werden."

    async def reply(self, text):
        t = text.lower().strip().rstrip(".!?")
        if re.search(r"\b(abbrechen|stornieren)\b", t):
            return "In Ordnung, ich nehme keinen Bestellwunsch auf. Auf Wiederhören.", True
        if self.stage == "start" and re.search(r"\b(verkaufen|anbieten|werbung)\b", t) and not re.search(r"\b(kaufen|bestellen|brauche)\b", t):
            return self.cfg["decline"], True
        n = quantity(t) if self.stage in ("start","quantity") or "liter" in t else 0
        if 0 < n <= 100000:
            p = Decimal(self.cfg["prices"][0 if n<1000 else 1 if n<2000 else 2 if n<3000 else 3])
            self.order.update(liters=n, price_per_liter=str(p), total=str(n*p), price_source="configured_test_price")
            self.stage = "accept"
            return f"Gerne, {number(n)} Liter kosten unverbindlich {money(n*p)}. Passt das für Sie?", False
        if not self.order.get("liters"):
            self.stage = "quantity"
            return "Wie viele Liter Heizöl benötigen Sie?", False
        if re.search(r"\b(adresse|anschrift|lieferadresse)\b", t) and self.stage != "address":
            self.stage = "address"
            return "Natürlich. Wie lautet die richtige Lieferadresse?", False
        if self.stage == "accept":
            if yes(t):
                return self.next_question(), False
            return "Welche Menge oder welchen Preiswunsch haben Sie?", False
        if self.stage == "address":
            try:
                address = await check_address(text)
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                return "Die Adressprüfung ist gerade nicht erreichbar. Bitte versuchen Sie es später oder sprechen Sie mit einem Mitarbeiter.", False
            if not address:
                return "Ich konnte die Adresse nicht eindeutig finden. Bitte nennen Sie Straße, Hausnummer, Postleitzahl und Ort noch einmal.", False
            self.order["address"] = address
            self.stage = "address_confirm"
            return f"Meinen Sie {address}?", False
        if self.stage == "address_confirm":
            if yes(t):
                return self.next_question(), False
            self.stage = "address"
            return "Wie lautet die richtige Adresse?", False
        if self.stage in ("delivery","slot") or re.search(r"\b(liefertermin|uhr|montags?|mittwochs?|donnerstags?|dienstags?|freitags?|schnellstmöglich)\b", t):
            if self.stage == "slot" and yes(t) and not re.search(r"\b(aber|erst|nur)\b",t):
                self.stage = "confirm"
                return self.summary(), False
            return self.propose(t), False
        if self.stage == "confirm":
            if not yes(t):
                return "Was möchten Sie ändern, die Menge, die Adresse oder den Liefertermin?", False
            self.directory.mkdir(parents=True, exist_ok=True)
            record = dict(self.order, status="requested", created_at=datetime.now(ZoneInfo("Europe/Berlin")).isoformat())
            with (self.directory / (uuid.uuid4().hex + ".json")).open("x", encoding="utf-8") as file:
                json.dump(record, file, ensure_ascii=False, indent=2)
            self.stage = "done"
            return "Vielen Dank. Ihr Bestellwunsch ist aufgenommen. Preis und Liefertermin werden noch bestätigt. Auf Wiederhören.", True
        return "Was möchten Sie ändern?", False
