"""Native bidirectional Google audio for SIP."""
import asyncio
import audioop
import base64
import json
import logging
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
import websockets
from .local_settings import load
from .address import check_address
from .agent_features import price, slots, prompt as business_prompt
from .gp_client import gp_call, GPUnavailable
from .prompts.heizoel_fischer import GP_TOOL_POLICY

log = logging.getLogger(__name__)
TOOLS = [{"name":"get_price","description":"Unverbindlichen Testpreis berechnen","parameters":{"type":"OBJECT","properties":{"liters":{"type":"INTEGER"}},"required":["liters"]}},{"name":"check_address","description":"Straße, PLZ und Ort prüfen, keine Hausnummernprüfung","parameters":{"type":"OBJECT","properties":{"address":{"type":"STRING"}},"required":["address"]}},{"name":"end_call","description":"Nach gesprochener Verabschiedung Anruf beenden","parameters":{"type":"OBJECT","properties":{}}}]

TOOLS += [{"name":"suggest_slots","description":"Unverbindliche Lieferfenster, Montag=0","parameters":{"type":"OBJECT","properties":{"days":{"type":"ARRAY","items":{"type":"INTEGER"}},"earliest":{"type":"STRING","description":"HH:MM"}}}}]

TOOLS += [
    {"name":"find_customer","description":"Geschäftspartner anhand der vom Telefon übermittelten Rufnummer oder eines vom Anrufer genannten Namens suchen. Eine Zuordnung muss anschließend mit confirm_customer geprüft werden; bei Mehrfachtreffern nie raten.","parameters":{"type":"OBJECT","properties":{"phone":{"type":"STRING","description":"Anrufernummer oder vom Kunden genannte Telefonnummer, optional."},"name":{"type":"STRING","description":"Vorname/Nachname oder Firma, falls Rufnummer unbekannt oder Treffer nicht eindeutig."}}}},
    {"name":"confirm_customer","description":"Einen gefundenen GP eindeutig mit ausgesprochenem Namen plus gespeicherter Rufnummer oder Postleitzahl prüfen. Erst nach Erfolg gespeicherte Anschrift nutzen.","parameters":{"type":"OBJECT","properties":{"customer_id":{"type":"STRING","description":"Interne ID aus find_customer, niemals aussprechen."},"name":{"type":"STRING","description":"Vom Kunden genannter Name/Firma."},"postal_code":{"type":"STRING","description":"Vom Kunden genannte Postleitzahl, falls Nummer nicht zur Identifizierung genügt."}},"required":["customer_id","name"]}},
    {"name":"create_customer","description":"Nach ausdrücklicher Zustimmung einen neuen GP in inertia_dev anlegen (Rolle Sonstige). Nur nach erfolgloser Suche; vollständiger Name oder Firma, Telefonnummer, Straße, Hausnummer, PLZ und Ort erforderlich.","parameters":{"type":"OBJECT","properties":{"first_name":{"type":"STRING"},"last_name":{"type":"STRING"},"company":{"type":"STRING"},"phone":{"type":"STRING"},"street":{"type":"STRING"},"house_number":{"type":"STRING"},"postal_code":{"type":"STRING"},"city":{"type":"STRING"},"confirmed_by_caller":{"type":"BOOLEAN","description":"True nur nach ausdrücklicher Zustimmung zur GP-Neuanlage."}},"required":["phone","street","house_number","postal_code","city","confirmed_by_caller"]}},
    {"name":"save_order_note","description":"Nach eindeutiger mündlicher Bestätigung den unverbindlichen Heizöl-Bestellwunsch zum verifizierten Geschäftspartner in dessen Notizen speichern. Gesamtpreis wird SERVERSEITIG mit get_price berechnet; keine Lieferzusage. Nur nach saved=true Erfolg bestätigen.","parameters":{"type":"OBJECT","properties":{"liters":{"type":"INTEGER","description":"Bestätigte Literzahl."},"delivery_address":{"type":"STRING","description":"Vollständige bestätigte Lieferadresse."},"delivery_window":{"type":"STRING","description":"Exakter bestätigter delivery_window-Wert aus suggest_slots."},"urgent":{"type":"BOOLEAN"},"callback_requested":{"type":"BOOLEAN","description":"True ausschließlich nach ausdrücklicher Zustimmung zum Rückruf."},"callback_number":{"type":"STRING"},"notes":{"type":"STRING","description":"Zusätzliche Lieferhinweise und Kundenwünsche."},"confirmed_by_caller":{"type":"BOOLEAN","description":"True erst nach eindeutiger Zustimmung zur gesamten Zusammenfassung."}},"required":["liters","delivery_address","delivery_window","urgent","callback_requested","confirmed_by_caller"]}},
]

class LiveVoice:
    def __init__(self, ua, session):
        self.ua, self.session = ua, session
        self.cfg = load()
        self.queue = asyncio.Queue(maxsize=250)
        self.task = None
        self.ws = None
        self.state = None
        self.lock = asyncio.Lock()
        self.ending = False
        self.end_deadline = None
        self.ready = asyncio.Event()
        self.customer_context = None
        self.initial_customer_lookup = None
        self.offered_windows = set()

    async def send_audio(self, pcm):
        if not self.queue.full():
            self.queue.put_nowait(pcm)

    async def send(self, data):
        async with self.lock:
            await self.ws.send(json.dumps(data))

    async def pump(self):
        while True:
            pcm = await self.queue.get()
            pcm, self.state = audioop.ratecv(pcm,2,1,24000,16000,self.state)
            await self.send({"realtimeInput":{"audio":{"mimeType":"audio/pcm;rate=16000","data":base64.b64encode(pcm).decode()}}})

    async def tool(self, call):
        name, args = call.get("name"), call.get("args",{})
        try:
            if name == "get_price":
                n = int(args["liters"])
                if not 0<n<=100000: raise ValueError()
                result = price(self.cfg,n)
            elif name == "check_address":
                result = {"address":await check_address(args["address"]),"house_number_verified":False}
            elif name == "suggest_slots":
                result = slots(self.cfg,args.get("days"),args.get("earliest"))
                for s in result["suggestions"]:
                    s["delivery_window"] = f"{s['date']} {s['from']}-{s['to']}"
                    self.offered_windows.add(s["delivery_window"])
            elif name == "find_customer":
                phone = args.get("phone") or (self.session.number if not args.get("name") else None)
                if not args.get("phone") and not args.get("name") and self.initial_customer_lookup is not None:
                    result = self.initial_customer_lookup
                else:
                    result = await gp_call("find_customer", {"phone":phone, "name":args.get("name")})
            elif name == "confirm_customer":
                result = await gp_call("confirm_customer", {"customer_id":args["customer_id"], "name":args["name"], "phone":self.session.number, "postal_code":args.get("postal_code")})
                if result.get("status") == "verified":
                    self.customer_context = result
                    result = {k:v for k,v in result.items() if k != "verification_token"}
            elif name == "create_customer":
                result = await gp_call("create_customer", args)
                if result.get("status") == "verified":
                    self.customer_context = result
                    result = {k:v for k,v in result.items() if k != "verification_token"}
            elif name == "save_order_note":
                if not self.customer_context:
                    result = {"error":"Kunde noch nicht bestätigt; zuerst confirm_customer oder create_customer ausführen."}
                elif args.get("confirmed_by_caller") is not True:
                    result = {"error":"Ausdrückliche Zustimmung des Kunden erforderlich."}
                elif args.get("delivery_window") not in self.offered_windows:
                    result = {"error":"suggest_slots nutzen und exakten delivery_window-Wert mit Datum und Uhrzeit bestätigen lassen."}
                else:
                    n = int(args["liters"])
                    quote = price(self.cfg, n)
                    payload = {
                        "customer_id":self.customer_context["customer_id"],
                        "verification_token":self.customer_context["verification_token"],
                        "request_id":str(uuid.uuid5(uuid.NAMESPACE_URL, "voicepilot:"+self.session.call_id)),
                        "confirmed_by_caller":True,
                        "liters":n,
                        "total_price_eur":str(Decimal(quote["total"]).quantize(Decimal("0.01"))),
                        "delivery_address":args["delivery_address"],
                        "delivery_window":args["delivery_window"],
                        "urgent":args["urgent"],
                        "callback_requested":args["callback_requested"],
                        "callback_number":args.get("callback_number"),
                        "notes":args.get("notes") or "",
                    }
                    result = await gp_call("save_order_note", payload)
            elif name == "end_call":
                self.ending = True
                self.end_deadline = asyncio.get_running_loop().time() + 8
                result = {"ok":True}
            else:
                result = {"error":"unknown tool"}
        except (GPUnavailable, ValueError, KeyError) as exc:
            result = {"error":str(exc) if isinstance(exc, GPUnavailable) else "Tool-Eingabe unvollständig oder ungültig."}
        except Exception:
            log.exception("Gemini tool failed: %s", name)
            result = {"error":"Tool konnte Anfrage nicht verarbeiten"}
        return {"id":call.get("id"),"name":name,"response":result}

    async def run(self):
        outcome = "failed"
        pump = None
        try:
            key = self.cfg.get("llm_key")
            if not key: raise ValueError("Google API key missing")
            model = self.cfg.get("llm_model","gemini-4-live")
            if "flash-lite" in model: model = "gemini-4-live"
            self.session.usage = {"model": model, "reported": False}
            url = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            async with websockets.connect(url+"?key="+key, max_size=8*1024*1024, open_timeout=10) as self.ws:
                prompt = self.cfg["live_prompt"]+"\nAktuelle Ortszeit: "+datetime.now(ZoneInfo("Europe/Berlin")).isoformat()+business_prompt(self.cfg)+"\n"+GP_TOOL_POLICY+"\nNach Begrüßung warten. Bei Bestellung zuerst fehlende Menge erfragen. Bei eindeutigem Rufnummerntreffer nur Namen zur Verifizierung erfragen, keine PLZ. Nach Verifizierung mehrere Anschriften mit Straße und Ort zur Auswahl nennen, sofern keine eindeutige Lieferanschrift genannt wurde. Abweichende Ortsangaben niemals überschreiben, gezielt klären. Vor Speicherung suggest_slots nutzen und Datum samt Uhrzeit bestätigen lassen. Nach Abschied sofort end_call."
                await self.send({"setup":{"model":"models/"+model.removeprefix("models/"),"generationConfig":{"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":self.cfg["live_voice"]}}}},"systemInstruction":{"parts":[{"text":prompt}]},"tools":[{"functionDeclarations":TOOLS}],"inputAudioTranscription":{},"outputAudioTranscription":{}}})
                first = json.loads(await asyncio.wait_for(self.ws.recv(),15))
                if "setupComplete" not in first: raise RuntimeError("Gemini setup not accepted")
                opening = "Das Telefonat beginnt. Begrüße den Gesprächspartner jetzt."
                if self.session.direction == "inbound":
                    number = str(self.session.number or "")
                    if sum(c.isdigit() for c in number) >= 6:
                        try:
                            self.initial_customer_lookup = await asyncio.wait_for(
                                gp_call("find_customer", {"phone": number}), timeout=3)
                        except (GPUnavailable, asyncio.TimeoutError):
                            log.warning("Initial GP lookup unavailable")
                    if self.initial_customer_lookup is not None:
                        opening += "\nInterner GP-Suchstatus (nicht vorlesen): " + json.dumps(self.initial_customer_lookup, ensure_ascii=False) + "\nBei eindeutigem Treffer den Namen vom Anrufer bestätigen lassen, nicht die bereits bekannte Rufnummer erneut erfragen. Erst nach confirm_customer Kundendaten verwenden."
                    else:
                        opening += "\nGP-Suche noch nicht erfolgreich durchgeführt. Bei Bestellwunsch zuerst find_customer ohne Argumente aufrufen; bei unbekannter Nummer nach Namen suchen."
                if self.session.direction == "outbound" and self.session.prompt:
                    opening += "\nGesprächskontext und Auftrag (nicht wörtlich vorlesen):\n" + self.session.prompt
                await self.send({"clientContent":{"turns":[{"role":"user","parts":[{"text":opening}]}],"turnComplete":True}})
                self.ready.set()
                pump = asyncio.create_task(self.pump())
                while True:
                    try:
                        if self.end_deadline is None:
                            raw = await self.ws.recv()
                        else:
                            raw = await asyncio.wait_for(self.ws.recv(), max(0.01, self.end_deadline - asyncio.get_running_loop().time()))
                    except asyncio.TimeoutError:
                        if self.ending:
                            outcome = "completed"
                            break
                        raise
                    msg = json.loads(raw)
                    usage = msg.get("usageMetadata")
                    if isinstance(usage, dict):
                        self.session.usage = {"model": model, "reported": True, **usage}
                    content = msg.get("serverContent",{})
                    for part in content.get("modelTurn",{}).get("parts",[]):
                        audio = part.get("inlineData",{})
                        if audio.get("data"):
                            await self.ua.rtp.send_pcm24(base64.b64decode(audio["data"]))
                    for field, role in (("inputTranscription","caller"),("outputTranscription","agent")):
                        t = content.get(field,{}).get("text")
                        if t:
                            self.session.add_transcript(role,t)
                            await self.ua.manager.emit("transcript.final",self.session)
                    calls = msg.get("toolCall",{}).get("functionCalls",[])
                    if calls:
                        await self.send({"toolResponse":{"functionResponses":[await self.tool(c) for c in calls]}})
                    if self.ending and (content.get("turnComplete") or content.get("generationComplete")):
                        await self.ua.rtp.drain(timeout=5)
                        outcome = "completed"
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Gemini Live failed: %s",type(exc).__name__)
        finally:
            if pump:
                pump.cancel()
                await asyncio.gather(pump,return_exceptions=True)
            if self.ua.manager.active is self.session and not self.session.ending:
                await self.ua.manager.hangup(outcome=outcome)

    async def stop(self):
        if self.task and self.task is not asyncio.current_task(): self.task.cancel()

    async def say(self, text):
        await asyncio.wait_for(self.ready.wait(), 20)
        if not self.ws or self.ending:
            raise RuntimeError("Gemini Live session unavailable")
        await self.steer("Sprich folgenden Text zum Gesprächspartner: " + text)

    async def steer(self,text=None,speed=None):
        if text and self.ws:
            await self.send({"clientContent":{"turns":[{"role":"user","parts":[{"text":text}]}],"turnComplete":True}})
