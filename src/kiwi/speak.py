"""Kiwi's voice: OpenAI text to speech, streamed to the speakers, interruptible."""

from __future__ import annotations

import hashlib
import queue
import threading
from typing import Callable, Iterator

import httpx

from . import config, usage, voice

RATE = 24_000  # what the API's `pcm` format is
CHUNK = 2_400  # 50 ms of int16 mono: how quickly she can be cut off
STYLE = (
    "A confident young woman, a witty revolutionary with a regal, Doctor Doom edge. "
    "Dry humour, warm but commanding. Speak at a brisk, quick pace with no long pauses."
)
# One connection, kept open: a new TLS handshake per sentence costs about half a second.
_client = httpx.Client(timeout=30)


def cache_path(text: str, settings: config.Settings):
    key = hashlib.sha256(f"{settings.tts_model}|{settings.tts_voice}|{STYLE}|{text}".encode()).hexdigest()[:24]
    return config.DATA_DIR / "voice-cache" / f"{key}.pcm"


def synthesize(text: str, settings: config.Settings) -> Iterator[bytes]:
    usage.count()
    with _client.stream(
        "POST",
        "https://api.openai.com/v1/audio/speech",
        headers={"Authorization": f"Bearer {settings.api_key}"},
        json={"model": settings.tts_model, "voice": settings.tts_voice, "input": text[:2000],
              "instructions": STYLE, "response_format": "pcm"},
    ) as res:
        if res.status_code != 200:
            raise RuntimeError(f"OpenAI could not produce speech (HTTP {res.status_code}).")
        yield from res.iter_bytes(CHUNK)


def open_output():
    import sounddevice as sd

    stream = sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16")
    stream.start()
    return stream


class Speaker:
    def __init__(
        self,
        on_state: Callable[[bool], None] = lambda speaking: None,
        on_level: Callable[[float], None] = lambda level: None,
        on_error: Callable[[str], None] = lambda message: None,
        source=synthesize,
        output=open_output,
    ):
        self.on_state, self.on_level, self.on_error = on_state, on_level, on_error
        self.source, self.output = source, output
        self.enabled = True
        self._generation = 0  # bumped by hush(): anything queued before it is dropped
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="kiwi-voice", daemon=True)
        self._thread.start()

    def say(self, text: str, cache: bool = False) -> None:
        """`cache`: a stock line. Generated once, then played from disk: instant and free."""
        if self.enabled and text.strip():
            self._queue.put((self._generation, text, cache))

    def hush(self) -> None:
        """Stop talking now, and forget anything still waiting to be said."""
        self._generation += 1

    def wait(self) -> None:
        self._queue.join()

    def _run(self) -> None:
        while True:
            generation, text, cache = self._queue.get()
            try:
                if generation == self._generation:
                    self._play(generation, text, cache)
            except Exception as exc:
                self.on_error(f"My voice isn't working: {exc}")
            finally:
                self._queue.task_done()

    def _audio(self, text: str, settings: config.Settings, cache: bool) -> Iterator[bytes]:
        if not cache:
            yield from self.source(text, settings)
            return
        path = cache_path(text, settings)
        if path.is_file():
            yield path.read_bytes()
            return
        whole = b""
        for data in self.source(text, settings):
            whole += data
            yield data
        if whole:  # only reached when the line was not cut off
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(whole)

    def _play(self, generation: int, text: str, cache: bool) -> None:
        settings = config.load()
        if not settings.api_key:
            return
        out = None
        rest = b""
        try:
            for data in self._audio(text, settings, cache):
                data = rest + data
                even = len(data) // 2 * 2
                data, rest = data[:even], data[even:]
                for i in range(0, len(data), CHUNK):
                    if generation != self._generation or not self.enabled:
                        if out is not None:
                            out.abort()
                        return
                    if out is None:
                        out = self.output()
                        self.on_state(True)
                    piece = data[i : i + CHUNK]
                    self.on_level(voice.loudness(piece))
                    out.write(piece)
            if out is not None:
                out.stop()  # lets the last buffered audio finish
        finally:
            if out is not None:
                out.close()
                self.on_level(0.0)
                self.on_state(False)
