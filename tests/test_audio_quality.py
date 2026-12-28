"""Audio conditioning and packet playout contract checks."""
import asyncio
import math
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.audio_quality import JitterBuffer, SpeechProcessor, FRAME_BYTES
from app.sip import RTPProtocol


def test_jitter_reorders_wraparound_and_drops_duplicates():
    jitter = JitterBuffer()
    assert jitter.push(65535, b"a")
    assert jitter.push(1, b"c")
    assert jitter.push(0, b"b")
    assert not jitter.push(0, b"b")
    assert [jitter.pop(b"x") for _ in range(3)] == [b"a", b"b", b"c"]
    assert not jitter.push(0, b"b")
    assert jitter.status()["packets_late"] == 1
    assert jitter.status()["packets_reordered"] == 1


def test_jitter_conceals_gap_and_resynchronizes():
    jitter = JitterBuffer()
    jitter.push(10, b"a" * 160)
    jitter.push(12, b"c" * 160)
    assert jitter.pop(b"x") == b"a" * 160
    assert jitter.pop(b"x") == b"x" * 160
    assert jitter.pop(b"x") == b"c" * 160
    assert jitter.status()["packets_lost"] == 1
    jitter.push(1000, b"d" * 160)
    assert jitter.pop(b"x") == b"d" * 160
    for _ in range(jitter.MAX_MISSING):
        assert jitter.pop(b"x") is not None
    assert jitter.pop(b"x") is None
    jitter.reset()
    assert jitter.status()["packets_received"] == 0


def test_speex_dsp_processing_and_reset():
    processor = SpeechProcessor()
    try:
        if not processor.lib:
            pytest.skip("native SpeexDSP is installed in the production Docker image")
        assert processor.status() == {"aec": True, "agc": True, "ns": True}
        tone = struct.pack("<160h", *(int(800 * math.sin(i / 10)) for i in range(160)))
        for i in range(50):
            processor.reference(tone, i * .02)
            assert len(processor.process(tone, i * .02)) == FRAME_BYTES
        processor.reset()
        assert not processor.references
        assert all(processor.status().values())
    finally:
        processor.close()


@pytest.mark.asyncio
async def test_rtp_receive_reorders_in_single_worker_and_cleans_up():
    realtime = SimpleNamespace(send_audio=AsyncMock())
    session = SimpleNamespace(realtime=realtime, ending=False)
    ua = SimpleNamespace(
        ambient=SimpleNamespace(enabled=False),
        config=SimpleNamespace(codec="pcmu"),
        manager=SimpleNamespace(active=session),
    )
    rtp = RTPProtocol(ua)
    # Verify the packet timing independently from the native DSP.
    rtp._dsp.close()
    rtp._dsp.lib = None
    rtp._jitter.TARGET_DELAY = .025
    def packet(seq, value):
        return struct.pack("!BBHII", 0x80, 0, seq, seq * 160, 7) + value * 160
    try:
        for seq, value in [(10, b"\xff"), (12, b"\xdd"), (11, b"\xee")]:
            rtp.datagram_received(packet(seq, value), ("127.0.0.1", 4000))
        await asyncio.sleep(.10)
        assert realtime.send_audio.await_count >= 3
        assert rtp.audio_quality()["packets_reordered"] == 1
        assert rtp.audio_quality()["packets_received"] == 3
    finally:
        await rtp.stop_sender()
    assert rtp._receive_task is None
    assert rtp.audio_quality()["packets_received"] == 0


@pytest.mark.parametrize("silence,encode,decode", [
    (b"\xff", "lin2ulaw", "ulaw2lin"),
    (b"\xd5", "lin2alaw", "alaw2lin"),
])
def test_isolated_loss_preserves_attenuated_audio(silence, encode, decode):
    import audioop
    jitter = JitterBuffer()
    frame = getattr(audioop, encode)(struct.pack("<160h", *([4000] * 160)), 2)
    jitter.push(10, frame)
    jitter.push(12, frame)
    assert jitter.pop(silence) == frame
    concealed = jitter.pop(silence)
    level = audioop.rms(getattr(audioop, decode)(concealed, 2), 2)
    assert 1000 < level < 3000
    assert jitter.pop(silence) == frame
    assert jitter.pop(silence) == silence * 160


def test_adaptive_jitter_target_is_bounded():
    jitter = JitterBuffer()
    for i in range(100):
        jitter.observe_arrival(i * .02, i * 160)
    assert jitter.target_delay() == .060
    for i in range(100, 200):
        jitter.observe_arrival(i * .02 + (i % 2) * .080, i * 160)
    assert .060 < jitter.target_delay() <= .120
    jitter.reset()
    assert jitter.target_delay() == .060


def test_echo_delay_estimator_rejects_silence_and_tracks_match():
    import random
    rng = random.Random(42)
    processor = SpeechProcessor()
    try:
        frame = struct.pack("<160h", *(rng.randint(-6000, 6000) for _ in range(160)))
        processor.references.append((1.0, frame))
        for _ in range(30):
            processor.estimate_delay(frame, 1.3)
        assert .24 < processor.echo_delay < .27
        previous = processor.echo_delay
        processor.estimate_delay(bytes(320), 1.3)
        assert processor.echo_delay == previous
    finally:
        processor.close()
