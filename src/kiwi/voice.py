"""Push to talk: record the microphone, transcribe with OpenAI."""

from __future__ import annotations

import array
import io
import math
import wave

import httpx

from . import usage

RATE = 16_000


class Recorder:
    def __init__(self):
        self._chunks: list[bytes] = []
        self._stream = None
        self.level = 0.0  # loudness now, 0..1, for the orb

    def warm_up(self) -> None:
        """Load the audio driver now: the first use takes a second or more,
        which would otherwise cut off the start of the first request. Nothing
        is recorded."""
        try:
            import sounddevice as sd

            sd.check_input_settings(samplerate=RATE, channels=1, dtype="int16")
        except Exception:
            pass  # no microphone: the mic button will say so when pressed

    def _heard(self, data, *_) -> None:
        chunk = bytes(data)
        self._chunks.append(chunk)
        self.level = loudness(chunk)

    def start(self) -> None:
        import sounddevice as sd

        self._chunks = []
        self._stream = sd.RawInputStream(
            samplerate=RATE, channels=1, dtype="int16",
            callback=self._heard,
        )
        self._stream.start()

    def stop(self) -> bytes | None:
        """The recording as WAV, or None if it was too short to hold words."""
        stream, self._stream = self._stream, None
        if stream is None:
            return None
        stream.stop()
        stream.close()
        self.level = 0.0
        pcm = b"".join(self._chunks)
        if len(pcm) < RATE * 2 * 0.4:
            return None
        return to_wav(pcm)


def loudness(pcm: bytes) -> float:
    samples = array.array("h", pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return min(1.0, rms / 6000)


def to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def transcribe(wav: bytes, api_key: str, model: str) -> str:
    usage.count()
    res = httpx.post(
        "https://api.openai.com/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("speech.wav", wav, "audio/wav")},
        data={"model": model},
        timeout=30,
    )
    if res.status_code != 200:
        raise RuntimeError(f"OpenAI could not transcribe that (HTTP {res.status_code}).")
    return res.json().get("text", "").strip()
