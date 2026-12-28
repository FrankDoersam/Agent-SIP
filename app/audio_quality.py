"""Low-latency G.711 receive conditioning with native SpeexDSP and RTP reordering."""
from __future__ import annotations

import ctypes as C
import ctypes.util
import logging
import audioop
from collections import deque

log = logging.getLogger(__name__)
FRAME_SAMPLES = 160
FRAME_BYTES = FRAME_SAMPLES * 2
SILENCE_PCM = b"\x00" * FRAME_BYTES


def _load_speex():
    lib = C.CDLL(ctypes.util.find_library("speexdsp") or "libspeexdsp.so.1")
    state, integer, pcm = C.c_void_p, C.c_int, C.POINTER(C.c_int16)
    signatures = {
        "speex_echo_state_init": ([integer, integer], state),
        "speex_echo_state_destroy": ([state], None),
        "speex_echo_ctl": ([state, integer, state], integer),
        "speex_echo_cancellation": ([state, pcm, pcm, pcm], None),
        "speex_preprocess_state_init": ([integer, integer], state),
        "speex_preprocess_state_destroy": ([state], None),
        "speex_preprocess_ctl": ([state, integer, state], integer),
        "speex_preprocess_run": ([state, pcm], integer),
    }
    for name, (args, ret) in signatures.items():
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, ret
    return lib


class SpeechProcessor:
    """One independent 8 kHz, 20 ms echo canceller and preprocessor per RTP stream."""

    def __init__(self):
        self.lib = None
        self.echo = self.pre = None
        self.aec = self.agc = self.ns = False
        self.references = deque(maxlen=32)
        try:
            self.lib = _load_speex()
            self.reset()
        except (OSError, AttributeError):
            log.warning("SpeexDSP unavailable; receiving unprocessed audio")

    def _set(self, fn, state, request, value):
        arg = C.c_int(value)
        return fn(state, request, C.byref(arg)) == 0

    def close(self):
        if self.pre:
            self.lib.speex_preprocess_state_destroy(self.pre)
        if self.echo:
            self.lib.speex_echo_state_destroy(self.echo)
        self.echo = self.pre = None
        self.aec = self.agc = self.ns = False
        self.references.clear()

    def reset(self):
        self.close()
        if self.lib is None:
            return
        try:
            # 200 ms adaptive filter for delayed PBX/acoustic echo.
            self.echo = self.lib.speex_echo_state_init(FRAME_SAMPLES, 1600)
            self.pre = self.lib.speex_preprocess_state_init(FRAME_SAMPLES, 8000)
            if not self.echo or not self.pre:
                raise RuntimeError("SpeexDSP state allocation failed")
            self.aec = self._set(self.lib.speex_echo_ctl, self.echo, 24, 8000)
            ctl = self.lib.speex_preprocess_ctl
            self.ns = self._set(ctl, self.pre, 0, 1)
            self._set(ctl, self.pre, 18, -15)  # noise reduction, dB
            self.agc = self._set(ctl, self.pre, 2, 1)
            self._set(ctl, self.pre, 30, 12)  # cap gain to avoid amplifying room noise
            self._set(ctl, self.pre, 46, 8000)  # target level (PCM samples)
            if self.aec:
                ctl(self.pre, 24, self.echo)  # residual echo suppression
                self._set(ctl, self.pre, 20, -35)
                self._set(ctl, self.pre, 22, -12)  # preserve double-talk/barge-in
        except (RuntimeError, ValueError, C.ArgumentError):
            self.close()
            log.exception("Could not initialize SpeexDSP; receiving unprocessed audio")

    def __del__(self):
        self.close()

    def reference(self, pcm, now):
        """Keep actual transmitted audio, not queued or interrupted model audio."""
        if self.aec and len(pcm) == FRAME_BYTES:
            self.references.append((now, pcm))

    def process(self, pcm, capture_time):
        if len(pcm) != FRAME_BYTES or not self.pre:
            return pcm
        frame_type = C.c_int16 * FRAME_SAMPLES
        incoming = frame_type.from_buffer_copy(pcm)
        if self.aec:
            # Match the most recent playback at the original capture timeline;
            # the adaptive filter models the remaining network/acoustic delay.
            ref = SILENCE_PCM
            for when, candidate in reversed(self.references):
                if when <= capture_time:
                    if capture_time - when <= 0.035:
                        ref = candidate
                    break
            far_end = frame_type.from_buffer_copy(ref)
            cleaned = frame_type()
            self.lib.speex_echo_cancellation(self.echo, incoming, far_end, cleaned)
        else:
            cleaned = incoming
        if self.ns or self.agc:
            self.lib.speex_preprocess_run(self.pre, cleaned)
        return bytes(cleaned)

    def status(self):
        return {"aec": self.aec, "agc": self.agc, "ns": self.ns}


class JitterBuffer:
    """Bounded RTP packet resequencing with a 60 ms playout target."""

    TARGET_DELAY = 0.060
    MAX_PACKETS = 24
    MAX_MISSING = 3

    def __init__(self):
        self.reset()

    def reset(self):
        self.packets = {}
        self.expected = None
        self.started = False
        self.last_size = FRAME_SAMPLES
        self.last_payload = None
        self.missing = 0
        self.received = self.lost = self.late = self.reordered = self.concealed = 0

    @staticmethod
    def distance(seq, expected):
        return ((seq - expected + 32768) & 0xFFFF) - 32768

    def push(self, seq, payload):
        if self.expected is None:
            self.expected = seq
            self.started = False
            self.missing = 0
        delta = self.distance(seq, self.expected)
        if delta < 0:
            if not self.started and delta >= -self.MAX_PACKETS:
                self.expected = seq
                self.reordered += 1
            else:
                self.late += 1
                return False
        elif delta >= self.MAX_PACKETS:
            # Resynchronize after a large discontinuity instead of building latency.
            self.packets.clear()
            self.last_payload = None
            self.expected = seq
            self.missing = 0
        if seq in self.packets:
            return False
        if len(self.packets) >= self.MAX_PACKETS:
            self.late += 1
            return False
        if delta >= 0 and any(self.distance(s, seq) > 0 for s in self.packets):
            self.reordered += 1
        self.packets[seq] = payload
        self.received += 1
        return True

    def pop(self, silence_byte):
        if self.expected is None:
            return None
        self.started = True
        payload = self.packets.pop(self.expected, None)
        if payload is None:
            if not self.packets and self.missing >= self.MAX_MISSING:
                self.expected = None
                self.started = False
                self.missing = 0
                self.last_payload = None
                return None
            if self.packets and self.missing >= self.MAX_MISSING:
                # A long gap should not accumulate hundreds of milliseconds of silence.
                next_seq = min(self.packets, key=lambda seq: self.distance(seq, self.expected))
                self.lost += max(0, self.distance(next_seq, self.expected))
                self.expected = next_seq
                self.missing = 0
                return self.pop(silence_byte)
            self.missing += 1
            self.concealed += 1
            if self.packets:  # trailing silence alone does not prove a packet was lost
                self.lost += 1
            payload = silence_byte * self.last_size
            # Conceal only a short gap with attenuated previous speech.
            if self.packets and self.missing == 1 and self.last_payload:
                if silence_byte == b"\xff":
                    payload = audioop.lin2ulaw(audioop.mul(audioop.ulaw2lin(self.last_payload, 2), 2, 0.5), 2)
                elif silence_byte == b"\xd5":
                    payload = audioop.lin2alaw(audioop.mul(audioop.alaw2lin(self.last_payload, 2), 2, 0.5), 2)
        else:
            self.missing = 0
            self.last_size = len(payload)
            self.last_payload = payload
        self.expected = (self.expected + 1) & 0xFFFF
        return payload

    def status(self):
        return {"jitter_buffer": True, "jitter_target_ms": int(self.TARGET_DELAY * 1000),
                "packets_received": self.received, "packets_lost": self.lost,
                "packets_late": self.late, "packets_reordered": self.reordered,
                "packets_concealed": self.concealed}
