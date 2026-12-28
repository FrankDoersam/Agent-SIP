"""Native bidirectional Google audio for SIP."""
import asyncio
import audioop
import base64
import json
import logging
import os
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
import websockets
from .local_settings import load
from .address import check_address
from .agent_features import price, slots, prompt as business_prompt
from .gp_client import gp_call, GPUnavailable

log = logging.getLogger(__name__)
TOOLS = [{"name":"get_price","description":"Unverbindlichen Testpreis berechnen","parameters":{"type":"OBJECT","properties":{"liters":{"type":"INTEGER"}},"required":["liters"]}},{"name":"check_address","description":"Straße, PLZ und Ort prüfen, keine Hausnummernprüfung","parameters":{"type":"OBJECT","properties":{"address":{"type":"STRING"}},"required":["address"]}},{"name":"end_call","description":"Nach gesprochener Verabschiedung Anruf beenden","parameters":{"type":"OBJECT","properties":{}}}]

TOOLS += [{"name":"suggest_slots","description":"Unverbindliche Lieferfenster, Montag=0","parameters":{"type":"OBJECT","properties":{"days":{"type":"ARRAY","items":{"type":"INTEGER"}},"earliest":{"type":"STRING","description":"HH:MM"}}}}]

TOOLS += [
    {"name":"find_customer","description":"GP suchen; Treffer verifizieren.","parameters":{"type":"OBJECT","properties":{"phone":{"type":"STRING","description":"Optional; Standard Anrufernummer."},"name":{"type":"STRING","description":"Name/Firma bei Bedarf."}}}},
    {"name":"confirm_customer","description":"GP mit genanntem Namen und Rufnummer/PLZ prüfen.","parameters":{"type":"OBJECT","properties":{"customer_id":{"type":"STRING","description":"Interne Treffer-ID."},"name":{"type":"STRING","description":"Vom Kunden genannter Name/Firma."},"postal_code":{"type":"STRING","description":"PLZ bei Bedarf."}},"required":["customer_id","name"]}},
    {"name":"create_customer","description":"Neukunden Sonstige nach erfolgloser Suche und Zustimmung anlegen.","parameters":{"type":"OBJECT","properties":{"first_name":{"type":"STRING"},"last_name":{"type":"STRING"},"company":{"type":"STRING"},"phone":{"type":"STRING"},"street":{"type":"STRING"},"house_number":{"type":"STRING"},"postal_code":{"type":"STRING"},"city":{"type":"STRING"},"confirmed_by_caller":{"type":"BOOLEAN","description":"True nur nach ausdrücklicher Zustimmung zur GP-Neuanlage."}},"required":["phone","street","house_number","postal_code","city","confirmed_by_caller"]}},
    {"name":"save_order_note","description":"Bestätigten unverbindlichen Wunsch speichern; Erfolg nur saved=true.","parameters":{"type":"OBJECT","properties":{"liters":{"type":"INTEGER","description":"Bestätigte Literzahl."},"delivery_address":{"type":"STRING","description":"Vollständige bestätigte Lieferadresse."},"delivery_window":{"type":"STRING","description":"Bestätigter Wert aus delivery_windows."},"urgent":{"type":"BOOLEAN"},"callback_requested":{"type":"BOOLEAN","description":"Nur mit Rückrufzustimmung."},"callback_number":{"type":"STRING"},"notes":{"type":"STRING","description":"Zusätzliche Lieferhinweise und Kundenwünsche."},"confirmed_by_caller":{"type":"BOOLEAN","description":"Nur nach finaler Zustimmung."}},"required":["liters","delivery_address","delivery_window","confirmed_by_caller"]}},
]

TOOLS.append({"name":"get_knowledge","description":"Unternehmenswissen bei Bedarf abrufen.","parameters":{"type":"OBJECT","properties":{}}})


def compact_lookup(result):
    return {"status":result.get("status"), "customers":[{k:c[k] for k in ("customer_id","name") if k in c and (k != "name" or result.get("status") == "ambiguous")} for c in result.get("customers",[])]}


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
        self.audio_input_bytes = 0
        self.silence_bytes = 0
        self.skipped_audio_bytes = 0
        self.silence_threshold = int(os.getenv("VOICEPILOT_SILENCE_RMS", "-1"))
        self.silence_closed = False
        self.audio_output_bytes = 0
        self.lookup_cache = {}
        self.verified_response = None
        self.saved_response = None
        self.tool_counts = {}
        self.read_cache = {}

    async def send_audio(self, pcm):
        if not self.queue.full():
            self.queue.put_nowait(pcm)

    async def send(self, data):
        async with self.lock:
            await self.ws.send(json.dumps(data, ensure_ascii=False, separators=(",",":")))

    async def pump(self):
        while True:
            pcm = await self.queue.get()
            pcm, self.state = audioop.ratecv(pcm,2,1,24000,16000,self.state)
            if self.silence_threshold > 0 and pcm and audioop.rms(pcm, 2) <= self.silence_threshold:
                self.silence_bytes += len(pcm)
                if self.silence_bytes > 32000:
                    if not self.silence_closed:
                        await self.send({"realtimeInput":{"audioStreamEnd":True}})
                        self.silence_closed = True
                    self.skipped_audio_bytes += len(pcm)
                    continue
            else:
                self.silence_bytes = 0
                self.silence_closed = False
            await self.send({"realtimeInput":{"audio":{"mimeType":"audio/pcm;rate=16000","data":base64.b64encode(pcm).decode()}}})
            self.audio_input_bytes += len(pcm)

    async def tool(self, call):
        name, args = call.get("name"), call.get("args",{})
        self.tool_counts[name] = self.tool_counts.get(name, 0) + 1
        self.session.usage = {**getattr(self.session, "usage", {}), "tool_counts": dict(self.tool_counts)}
        try:
            if name == "get_knowledge":
                result = {"knowledge":self.cfg.get("knowledge","")}
            elif name == "get_price":
                n = int(args["liters"])
                if not 0<n<=100000: raise ValueError()
                quote = price(self.cfg,n)
                result = {"total":quote["total"],"price_per_liter":quote["price_per_liter"]}
            elif name == "check_address":
                key = ("address", args["address"].strip().casefold())
                if key not in self.read_cache:
                    self.read_cache[key] = {"address":await check_address(args["address"]),"house_number_verified":False}
                result = self.read_cache[key]
            elif name == "suggest_slots":
                windows = [f"{s['date']} {s['from']}-{s['to']}" for s in slots(self.cfg,args.get("days"),args.get("earliest"))["suggestions"]]
                self.offered_windows.update(windows)
                result = {"delivery_windows":windows,"binding":False}
            elif name == "find_customer":
                phone = args.get("phone") or (self.session.number if not args.get("name") else None)
                if not args.get("name") and (not args.get("phone") or args.get("phone") == self.session.number) and self.initial_customer_lookup is not None:
                    result = self.initial_customer_lookup
                else:
                    cache_key = (phone, args.get("name"))
                    if cache_key not in self.lookup_cache:
                        self.lookup_cache[cache_key] = await gp_call("find_customer", {"phone":phone, "name":args.get("name")})
                    result = self.lookup_cache[cache_key]
                result = compact_lookup(result)
            elif name == "confirm_customer":
                if self.customer_context and self.customer_context["customer_id"] == args["customer_id"]:
                    return {"id":call.get("id"),"name":name,"response":self.verified_response}
                result = await gp_call("confirm_customer", {"customer_id":args["customer_id"], "name":args["name"], "phone":self.session.number, "postal_code":args.get("postal_code")})
                if result.get("status") == "verified":
                    self.customer_context = result
                    result = {"status":"verified", "addresses":[{k:a.get(k) for k in ("street","house_number","postal_code","city")} for a in result.get("addresses",[])], "phone":result.get("phone") if not self.session.number else None}
                    self.verified_response = result
            elif name == "create_customer":
                result = await gp_call("create_customer", args)
                if result.get("status") == "verified":
                    self.customer_context = result
                    result = {"status":"verified", "addresses":[{k:a.get(k) for k in ("street","house_number","postal_code","city")} for a in result.get("addresses",[])], "phone":result.get("phone") if not self.session.number else None}
                    self.verified_response = result
            elif name == "save_order_note":
                if self.saved_response is not None:
                    result = {"saved":True,"duplicate":True,"message":"Bereits gespeichert; Änderungen nicht übernommen."}
                elif not self.customer_context:
                    result = {"error":"Kunde noch nicht bestätigt; zuerst confirm_customer oder create_customer ausführen."}
                elif args.get("confirmed_by_caller") is not True:
                    result = {"error":"Ausdrückliche Zustimmung des Kunden erforderlich."}
                elif args.get("delivery_window") not in self.offered_windows:
                    result = {"error":"Zeitfenster aus suggest_slots bestätigen."}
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
                        "urgent":args.get("urgent", False),
                        "callback_requested":args.get("callback_requested", False),
                        "callback_number":args.get("callback_number"),
                        "notes":args.get("notes") or "",
                    }
                    result = await gp_call("save_order_note", payload)
                    if result.get("saved") is True:
                        self.saved_response = result
                        result = {"saved":True}
                        self.session.usage["order_saved"] = True
            elif name == "end_call":
                self.session.usage["end_call_requested"] = True
                self.ending = True
                self.end_deadline = asyncio.get_running_loop().time() + 20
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
            
            self.session.usage = {"model": model, "reported": False}
            url = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            async with websockets.connect(url+"?key="+key, max_size=8*1024*1024, open_timeout=10) as self.ws:
                prompt = self.cfg["live_prompt"]+"\nOrtszeit: "+datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y-%m-%d %H:%M")+business_prompt(self.cfg)+"\nVorrang: Eine kurze Frage oder Antwort; Abschluss kompakt. GP-Treffer nicht offenlegen; bereits genannten Namen direkt verifizieren, sonst nur Nachnamen erfragen. Vorhandenen Suchstatus nutzen, nicht erneut suchen. Keine erneute Verifizierung nach Erfolg. Keine PLZ bei passender Nummer. Mehrere Adressen erst nach Verifizierung anbieten; Abweichungen klären. Kontakt vor Ort bestätigen und in notes speichern. Nur bestätigtes Tool-Zeitfenster speichern; Erfolg nur saved=true. Keine Lieferzusage. Nach Abschied end_call."
                self.session.usage["optimization_version"] = "compact-v2"
                self.session.usage["system_prompt_chars"] = len(prompt)
                self.session.usage["tool_schema_chars"] = len(json.dumps(TOOLS, ensure_ascii=False, separators=(",",":")))
                generation = {"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":self.cfg["live_voice"]}}}}
                # Only use documented thinking controls for recognized model families.
                model_id = model.removeprefix("models/").lower()
                if model_id.startswith("gemini-2.5-flash") and ("live" in model_id or "native-audio" in model_id):
                    generation["thinkingConfig"] = {"thinkingBudget":0}
                elif model_id.startswith(("gemini-3.1-flash-live", "gemini-4-live")):
                    generation["thinkingConfig"] = {"thinkingLevel":"MINIMAL"}
                self.session.usage["thinking_config"] = generation.get("thinkingConfig", {})
                self.session.usage["thinking_policy"] = "minimum_supported"
                if "thinkingConfig" in generation:
                    generation["thinkingConfig"]["includeThoughts"] = False
                await self.send({"setup":{"model":"models/"+model.removeprefix("models/"),"contextWindowCompression":{"triggerTokens":16384,"slidingWindow":{"targetTokens":8192}},"generationConfig":generation,"realtimeInputConfig":{"automaticActivityDetection":{"disabled":False,"startOfSpeechSensitivity":"START_SENSITIVITY_LOW","endOfSpeechSensitivity":"END_SENSITIVITY_LOW","prefixPaddingMs":200,"silenceDurationMs":700}},"systemInstruction":{"parts":[{"text":prompt}]},"tools":[{"functionDeclarations":TOOLS}],"inputAudioTranscription":{},"outputAudioTranscription":{}}})
                first = json.loads(await asyncio.wait_for(self.ws.recv(),15))
                if "setupComplete" not in first: raise RuntimeError("Gemini setup not accepted")
                opening = "Begrüßen, dann warten."
                if self.session.direction == "inbound":
                    number = str(self.session.number or "")
                    if sum(c.isdigit() for c in number) >= 6:
                        try:
                            self.initial_customer_lookup = await asyncio.wait_for(
                                gp_call("find_customer", {"phone": number}), timeout=3)
                        except (GPUnavailable, asyncio.TimeoutError):
                            log.warning("Initial GP lookup unavailable")
                    if self.initial_customer_lookup is not None:
                        opening += "\nInterner GP-Suchstatus (nicht vorlesen): " + json.dumps(compact_lookup(self.initial_customer_lookup), ensure_ascii=False, separators=(",",":"))
                    else:
                        opening += "\nBei Bestellung find_customer; Name als Fallback."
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
                            await self.ua.rtp.drain(timeout=20)
                            outcome = "completed"
                            break
                        raise
                    msg = json.loads(raw)
                    usage = msg.get("usageMetadata")
                    if isinstance(usage, dict):
                        self.session.usage.update({"model": model, "reported": True, **usage})
                    self.session.usage["audio_skipped_seconds"] = round(self.skipped_audio_bytes/32000,2)
                    content = msg.get("serverContent",{})
                    if content.get("interrupted"):
                        self.session.usage["interruptions"] = self.session.usage.get("interruptions", 0) + 1
                        dropped = self.ua.rtp.clear_playback()
                        self.session.usage["interrupted_rtp_packets"] = self.session.usage.get("interrupted_rtp_packets", 0) + dropped
                    for part in content.get("modelTurn",{}).get("parts",[]):
                        audio = part.get("inlineData",{})
                        if audio.get("data") and not part.get("thought", False) and not content.get("interrupted"):
                            pcm = base64.b64decode(audio["data"])
                            self.audio_output_bytes += len(pcm)
                            await self.ua.rtp.send_pcm24(pcm)
                    for field, role in (("inputTranscription","caller"),("outputTranscription","agent")):
                        t = content.get(field,{}).get("text")
                        if t:
                            self.session.add_transcript(role,t)
                            await self.ua.manager.emit("transcript.final",self.session)
                    calls = msg.get("toolCall",{}).get("functionCalls",[])
                    if calls:
                        await self.send({"toolResponse":{"functionResponses":[await self.tool(c) for c in calls]}})
                    if self.ending and (content.get("turnComplete") or content.get("generationComplete")):
                        await self.ua.rtp.drain(timeout=20)
                        outcome = "completed"
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("Gemini Live failed: %s",type(exc).__name__)
        finally:
            self.session.usage = {**getattr(self.session,"usage",{}), "audio_input_seconds":round(self.audio_input_bytes/32000,2), "audio_output_seconds":round(self.audio_output_bytes/48000,2), "audio_skipped_seconds":round(self.skipped_audio_bytes/32000,2)}
            if pump:
                pump.cancel()
                await asyncio.gather(pump,return_exceptions=True)
            if self.ua.manager.active is self.session:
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
