"""German speech formatting and low-memory on-demand XTTS v2 synthesis."""
import asyncio
import hashlib
import logging
import os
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
    import sys
    import tempfile
    speed = max(.7, min(1.3, float(speed)))
    speaker = os.getenv("AGENT_XTTS_SPEAKER", "Ana Florence")
    from .local_settings import license_accepted
    if not license_accepted():
        raise RuntimeError("XTTS license not accepted: open Agent settings and confirm license")
    cache = Path("/app/var/tts-cache")
    key = hashlib.sha256(f"xtts-v2:{speaker}:{speed}:{text}".encode()).hexdigest()
    async with _lock:
        cache.mkdir(parents=True, exist_ok=True)
        target = cache / (key + ".pcm")
        if target.exists():
            return target.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            wav = str(Path(tmp) / "speech.wav")
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "app.xtts_worker", wav, speaker, str(speed),
                stdin=asyncio.subprocess.PIPE,
                env={**os.environ, "OMP_NUM_THREADS":"2", "MKL_NUM_THREADS":"2",
                     "OPENBLAS_NUM_THREADS":"1", "TTS_HOME":"/app/var/xtts",
                     "COQUI_TOS_AGREED":"1"})
            try:
                await asyncio.wait_for(proc.communicate(text.encode()), 900)
                if proc.returncode:
                    raise RuntimeError("XTTS synthesis failed")
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            proc = await asyncio.create_subprocess_exec("sox", wav, "-t", "raw", "-r", "24000", "-c", "1", "-b", "16", "-e", "signed-integer", "-", stdout=asyncio.subprocess.PIPE)
            pcm, _ = await proc.communicate()
            if proc.returncode or not pcm:
                raise RuntimeError("XTTS audio conversion failed")
            target.write_bytes(pcm)
            return pcm
