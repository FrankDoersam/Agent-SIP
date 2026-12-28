FROM python:3.11-slim

WORKDIR /app

# Native AEC, AGC and noise suppression at the G.711 sample rate.
RUN apt-get update && apt-get install -y --no-install-recommends libspeexdsp1 \
    && rm -rf /var/lib/apt/lists/*

# Copy package metadata separately to make dependency-layer changes explicit.
COPY pyproject.toml README.md ./
COPY app/ ./app/
RUN pip install --no-cache-dir -e .

COPY static/ ./static/
COPY assets/ ./assets/
ENV AGENT_STATIC_GREETING=true
ENV AGENT_VOICE_MODE=local

# Host networking is used at runtime. Agent-SIP uses web 8090/TCP,
# MCP 8766/TCP, SIP 5062/UDP, and RTP 40000-40100/UDP.
CMD ["agent-sip"]
