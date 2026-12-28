"""Native bidirectional Google audio for SIP."""
import asyncio
import audioop
import base64
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
import websockets
from .local_settings import load
from .address import check_address
from .agent_features import price, slots, record, prompt as business_prompt

log = logging.getLogger(__name__)
TOOLS = [{"name":"get_price","description":"Unverbindlichen Testpreis berechnen","parameters":{"type":"OBJECT","properties":{"liters":{"type":"INTEGER"}},"required":["liters"]}},{"name":"check_address","description":"Straße, PLZ und Ort prüfen, keine Hausnummernprüfung","parameters":{"type":"OBJECT","properties":{"address":{"type":"STRING"}},"required":["address"]}},{"name":"end_call","description":"Nach gesprochener Verabschiedung Anruf beenden","parameters":{"type":"OBJECT","properties":{}}}]

TOOLS += [{"name":"suggest_slots","description":"Unverbindliche Lieferfenster, Montag=0","parameters":{"type":"OBJECT","properties":{"days":{"type":"ARRAY","items":{"type":"INTEGER"}},"earliest":{"type":"STRING","description":"HH:MM"}}}},{"name":"save_inquiry","description":"Nach ausdrücklicher Zustimmung unverbindlichen Kundenwunsch speichern","parameters":{"type":"OBJECT","properties":{"summary":{"type":"STRING"},"customer":{"type":"STRING"},"liters":{"type":"INTEGER"},"address":{"type":"STRING"},"delivery":{"type":"STRING"},"notes":{"type":"STRING"},"callback":{"type":"STRING"}},"required":["summary"]}}]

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
            elif name == "save_inquiry":
                result = {"id":record(args),"binding":False}
            elif name == "end_call":
                self.ending = True
                self.end_deadline = asyncio.get_running_loop().time() + 8
                result = {"ok":True}
            else:
                result = {"error":"unknown tool"}
        except Exception:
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
            url = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            async with websockets.connect(url+"?key="+key, max_size=8*1024*1024, open_timeout=10) as self.ws:
                prompt = self.cfg["live_prompt"]+"\nAktuelle Ortszeit: "+datetime.now(ZoneInfo("Europe/Berlin")).isoformat()+business_prompt(self.cfg)+"\nNach der Verabschiedung immer sofort end_call aufrufen. Warte nicht auf eine weitere Antwort."
                await self.send({"setup":{"model":"models/"+model.removeprefix("models/"),"generationConfig":{"responseModalities":["AUDIO"],"speechConfig":{"voiceConfig":{"prebuiltVoiceConfig":{"voiceName":self.cfg["live_voice"]}}}},"systemInstruction":{"parts":[{"text":prompt}]},"tools":[{"functionDeclarations":TOOLS}],"inputAudioTranscription":{},"outputAudioTranscription":{}}})
                first = json.loads(await asyncio.wait_for(self.ws.recv(),15))
                if "setupComplete" not in first: raise RuntimeError("Gemini setup not accepted")
                opening = "Das Telefonat beginnt. Begrüße den Gesprächspartner jetzt."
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
