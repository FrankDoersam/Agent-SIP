"""German speech formatting and low-memory on-demand Piper synthesis."""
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
    speed = max(.7, min(1.3, float(speed)))
    engine = os.getenv("AGENT_TTS_ENGINE", "piper")
    model = "/opt/piper/de_DE-thorsten-medium.onnx"
    cache = Path("/app/var/tts-cache")
    key = hashlib.sha256(f"v1:{engine}:{model}:{speed}:{text}".encode()).hexdigest()
    async with _lock:
        try:
            cache.mkdir(parents=True, exist_ok=True)
            target = cache / (key + ".pcm")
            if target.exists():
                return target.read_bytes()
        except OSError:
            target = None
        wav = b""
        if engine == "piper":
            try:
                proc = await asyncio.create_subprocess_exec(
                    "piper", "--model", model, "--length-scale", str(1/speed),
                    "--output-file", "/tmp/agent-piper.wav",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                    env={**os.environ, "OMP_NUM_THREADS":"1", "OPENBLAS_NUM_THREADS":"1"})
                try:
                    await asyncio.wait_for(proc.communicate((text+"\n").encode()), 60)
                    if proc.returncode == 0:
                        wav = Path("/tmp/agent-piper.wav").read_bytes()
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()
                    Path("/tmp/agent-piper.wav").unlink(missing_ok=True)
            except Exception:
                log.exception("Piper failed; using eSpeak fallback")
        if not wav:
            proc = await asyncio.create_subprocess_exec("espeak-ng", "-v", "de", "-s", str(int(155*speed)), "--stdout", text, stdout=asyncio.subprocess.PIPE)
            wav, _ = await proc.communicate()
        proc = await asyncio.create_subprocess_exec("sox", "-t", "wav", "-", "-t", "raw", "-r", "24000", "-c", "1", "-b", "16", "-e", "signed-integer", "-", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        pcm, _ = await proc.communicate(wav)
        if proc.returncode or not pcm:
            raise RuntimeError("Local TTS failed")
        if target is not None:
            try:
                target.write_bytes(pcm)
            except OSError:
                log.warning("Could not cache local speech")
        return pcm
