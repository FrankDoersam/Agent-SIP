"""German speech formatting and low-memory Piper synthesis."""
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

async def synthesize(text, speed=0.95):
    import tempfile
    import time
    speed = max(.7, min(1.3, float(speed)))
    cache = Path("/app/var/tts-cache")
    key = hashlib.sha256(f"piper-thorsten-high-v1:{speed}:{text}".encode()).hexdigest()
    async with _lock:
        cache.mkdir(parents=True, exist_ok=True)
        target = cache / (key + ".pcm")
        if target.exists():
            return target.read_bytes()
        started = time.monotonic()
        log.info("Piper synthesis started")
        with tempfile.TemporaryDirectory() as tmp:
            wav = str(Path(tmp) / "speech.wav")
            proc = await asyncio.create_subprocess_exec(
                "piper", "--model", "/opt/piper/voice.onnx",
                "--output_file", wav, "--length_scale", str(1/speed),
                stdin=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(proc.communicate((text+"\n").encode()), 90)
                if proc.returncode:
                    raise RuntimeError(f"Piper synthesis failed: {proc.returncode}")
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            proc = await asyncio.create_subprocess_exec("sox", wav, "-t", "raw", "-r", "24000", "-c", "1", "-b", "16", "-e", "signed-integer", "-", stdout=asyncio.subprocess.PIPE)
            pcm, _ = await proc.communicate()
            if proc.returncode or not pcm:
                raise RuntimeError("Piper audio conversion failed")
            target.write_bytes(pcm)
            log.info("Piper synthesis completed in %.2fs", time.monotonic()-started)
            return pcm
