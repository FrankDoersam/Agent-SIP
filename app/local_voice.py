"""Small offline German telephone assistant with deterministic pricing."""
import asyncio
import audioop
import json
import logging
import re
import os
from pathlib import Path
from decimal import Decimal
from vosk import Model, KaldiRecognizer
from .local_tts import synthesize, money, number
from .order_flow import OrderFlow, greeting

log = logging.getLogger(__name__)
_model = None
DEFAULT = {
    "greeting": "Guten Morgen, vielen Dank für Ihren Anruf. Wie kann ich Ihnen helfen?",
    "decline": "Vielen Dank für Ihr Angebot. Wir haben derzeit keinen Bedarf. Auf Wiederhören.",
    "speech_speed": 0.95,
    "prices": ["2.00", "1.95", "1.85", "1.80"]
}

def answer(text, waiting, cfg):
    t = text.lower()
    if re.search(r"\b(verkaufen|anbieten|werbung|angebot unterbreiten)\b", t) and not re.search(r"\b(kaufen|bestellen|benötige|brauche)\b", t):
        return cfg["decline"], False, True
    if waiting or re.search(r"heizöl|\böl\b", t):
        m = re.search(r"\b(\d[\d.]*)\s*(?:liter|$)", t)
        words = {"eintausend":1000,"tausend":1000,"zweitausend":2000,"dreitausend":3000,"viertausend":4000,"fünftausend":5000,"fünfhundert":500}
        n = int(m.group(1).replace(".", "")) if m else next((v for k,v in words.items() if k in t.split()),0)
        if 0 < n <= 100000:
            p = Decimal(cfg["prices"][0 if n<1000 else 1 if n<2000 else 2 if n<3000 else 3])
            return f"Bei {number(n)} Litern beträgt der unverbindliche Richtpreis {money(p)} pro Liter. Insgesamt sind das {money(n*p)}. Bitte lassen Sie den Preis durch einen Mitarbeiter bestätigen. Vielen Dank und auf Wiederhören.", False, True
        return "Wie viele Liter Heizöl benötigen Sie?", True, False
    return "Entschuldigung, geht es um eine Heizölbestellung oder ein Verkaufsangebot?", False, False

class LocalVoice:
    def __init__(self, ua, session):
        self.ua, self.session = ua, session
        self.queue = asyncio.Queue(maxsize=250)
        self.task = None
        self.speaking = True
        self.state = None
        self.cfg = dict(DEFAULT)
        path = Path("/app/var/local-voice.json")
        if path.exists():
            self.cfg.update(json.loads(path.read_text()))
        from .local_settings import load
        self.cfg.update(load())
        self.flow = OrderFlow(self.cfg)

    async def send_audio(self, pcm):
        if not self.speaking and not self.queue.full():
            self.queue.put_nowait(pcm)

    async def say(self, text):
        self.speaking = True
        try:
            pcm = await synthesize(text, self.cfg["speech_speed"])
            if self.ua.manager.active is self.session:
                await self.ua.rtp.send_pcm24(pcm + b"\0"*9600)
                await self.ua.rtp.drain(timeout=20)
                self.session.add_transcript("agent", text)
                await self.ua.manager.emit("transcript.final", self.session)
        finally:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.speaking = False

    async def run(self):
        global _model
        outcome = "failed"
        try:
            if _model is None:
                _model = await asyncio.to_thread(Model, "/opt/vosk-de")
            rec = KaldiRecognizer(_model, 16000)
            await asyncio.sleep(.5)
            await self.say(greeting(self.cfg))
            for _ in range(15):
                while True:
                    pcm = await asyncio.wait_for(self.queue.get(), 15)
                    pcm, self.state = audioop.ratecv(pcm, 2, 1, 24000, 16000, self.state)
                    if await asyncio.to_thread(rec.AcceptWaveform, pcm):
                        t = json.loads(rec.Result()).get("text", "")
                        if t:
                            break
                self.session.add_transcript("caller", t)
                await self.ua.manager.emit("transcript.final", self.session)
                response, end = self.flow.reply(t)
                await self.say(response)
                rec.Reset()
                if end:
                    break
            else:
                await self.say("Vielen Dank für Ihren Anruf. Auf Wiederhören.")
            outcome = "completed"
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Local voice session failed")
        finally:
            if self.ua.manager.active is self.session and not self.session.ending:
                await self.ua.manager.hangup(outcome=outcome)

    async def stop(self):
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()

    async def steer(self, text=None, speed=None):
        if text:
            await self.say(text)
