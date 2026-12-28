FROM python:3.11-slim

WORKDIR /app

# Copy package metadata separately to make dependency-layer changes explicit.
COPY pyproject.toml README.md ./
COPY app/ ./app/
RUN pip install --no-cache-dir -e .

COPY static/ ./static/
COPY assets/ ./assets/
RUN apt-get update && apt-get install -y --no-install-recommends sox libsndfile1 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir vosk==0.3.45 \
    && python -c "import urllib.request,zipfile; urllib.request.urlretrieve('https://alphacephei.com/vosk/models/vosk-model-small-de-0.15.zip','/tmp/de.zip'); zipfile.ZipFile('/tmp/de.zip').extractall('/opt')" \
    && mv /opt/vosk-model-small-de-0.15 /opt/vosk-de && rm /tmp/de.zip
RUN pip install --no-cache-dir piper-tts==1.3.0 num2words==0.5.14
RUN mkdir -p /opt/piper && python -c "import urllib.request; base='https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx'; urllib.request.urlretrieve(base,'/opt/piper/voice.onnx'); urllib.request.urlretrieve(base+'.json','/opt/piper/voice.onnx.json')"
ENV AGENT_TTS_ENGINE=piper
ENV AGENT_STATIC_GREETING=true
ENV AGENT_VOICE_MODE=local

# Host networking is used at runtime. Agent-SIP uses web 8090/TCP,
# MCP 8766/TCP, SIP 5062/UDP, and RTP 40000-40100/UDP.
CMD ["agent-sip"]
