"""German speech formatting and Azure Speech synthesis."""
import asyncio
import hashlib
import logging
from pathlib import Path
from decimal import Decimal
from num2words import num2words

log = logging.getLogger(__name__)
_lock = asyncio.Lock()

def number(n):
    return num2words(int(n), lang="de")

def money(value):
    cents = int((Decimal(value)*100).quantize(Decimal("1")))
    euros, rest = divmod(cents, 100)
    parts = []
    if euros:
        parts.append(("ein" if euros == 1 else number(euros)) + " Euro")
    if rest:
        parts.append(("ein" if rest == 1 else number(rest)) + " Cent")
    return " und ".join(parts) or "null Euro"

async def synthesize(text, speed=None):
    import httpx
    import re
    import time
    from xml.sax.saxutils import escape, quoteattr
    from .local_settings import load
    cfg = load()
    region = cfg["azure_region"]
    if not re.fullmatch(r"[a-z0-9]+", region):
        raise RuntimeError("Invalid Azure region")
    if not cfg["azure_key"]:
        raise RuntimeError("Azure Speech key missing; configure Agent settings")
    speed = max(.7, min(1.3, float(cfg["speech_speed"] if speed is None else speed)))
    rate = round((speed - 1) * 100)
    pitch = int(cfg["azure_pitch"])
    ssml = f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang={quoteattr(cfg["azure_language"])}><voice name={quoteattr(cfg["azure_voice"])}><prosody rate="{rate:+d}%" pitch="{pitch:+d}%">{escape(text)}</prosody></voice></speak>'
    cache = Path("/app/var/tts-cache")
    key = hashlib.sha256(f"azure-v1:{region}:{ssml}".encode()).hexdigest()
    target = cache / (key + ".pcm")
    async with _lock:
        if cfg["tts_cache"] and target.exists():
            return target.read_bytes()
        started = time.monotonic()
        async with httpx.AsyncClient(timeout=float(cfg["azure_timeout"])) as client:
            response = await client.post(f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1", headers={"Ocp-Apim-Subscription-Key": cfg["azure_key"], "Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": "raw-24khz-16bit-mono-pcm", "User-Agent": "Agent-SIP"}, content=ssml.encode("utf-8"))
        if response.status_code != 200:
            raise RuntimeError(f"Azure Speech HTTP {response.status_code}")
        pcm = response.content
        if not pcm or len(pcm) % 2:
            raise RuntimeError("Invalid Azure PCM response")
        if cfg["tts_cache"]:
            cache.mkdir(parents=True, exist_ok=True)
            target.write_bytes(pcm)
        log.info("Azure synthesis completed in %.2fs", time.monotonic()-started)
        return pcm
