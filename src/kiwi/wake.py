"""'Hey Kiwi'. Listens on this computer with a small offline model (Vosk, about 40 MB,
downloaded once). No audio leaves the laptop until the name has been heard."""

from __future__ import annotations

import json
import queue
import re
import threading
from typing import Callable

RATE = 16_000
MODEL = "vosk-model-small-en-us-0.15"


def is_wake(text: str) -> bool:
    # Both words, together: "the key we need" comes back as a lone "kiwi".
    return bool(re.search(r"(?:^|\s)hey kiwi(?:\s|$)", text))


class Spotter:
    """Feed it 16 kHz int16 mono audio; it says when the name was spoken."""

    def __init__(self):
        import vosk

        vosk.SetLogLevel(-1)
        self._vosk = vosk
        self._model = vosk.Model(model_name=MODEL)
        self.reset()

    def reset(self) -> None:
        self._rec = self._vosk.KaldiRecognizer(self._model, RATE, json.dumps(["hey kiwi", "[unk]"]))

    def feed(self, pcm: bytes) -> bool:
        if not self._rec.AcceptWaveform(pcm):
            return False
        return is_wake(json.loads(self._rec.Result()).get("text", ""))


class Listener:
    def __init__(self, on_wake: Callable[[], None], paused: Callable[[], bool],
                 on_status: Callable[[str], None] = lambda message: None):
        self.on_wake, self.paused, self.on_status = on_wake, paused, on_status
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), name="kiwi-wake", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self, stop: threading.Event) -> None:
        import sounddevice as sd

        try:
            spotter = Spotter()
            chunks: queue.Queue = queue.Queue(maxsize=200)

            def heard(data, *_):
                try:
                    chunks.put_nowait(bytes(data))
                except queue.Full:
                    pass

            with sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=4000, callback=heard):
                self.on_status('Listening for "Hey Kiwi", Sir.')
                was_paused = False
                while not stop.is_set():
                    try:
                        pcm = chunks.get(timeout=0.3)
                    except queue.Empty:
                        continue
                    if self.paused():
                        was_paused = True
                        continue
                    if was_paused:
                        spotter.reset()
                        was_paused = False
                    if spotter.feed(pcm) and not stop.is_set():
                        spotter.reset()
                        self.on_wake()
        except Exception as exc:
            self.on_status(f"I can't listen for my name right now: {exc}")


class EndOfSpeech:
    """Decides when the request after "Hey Kiwi" is over, from loudness samples."""

    def __init__(self, threshold: float = 0.06, quiet_s: float = 1.3, give_up_s: float = 6.0, max_s: float = 15.0):
        self.threshold, self.quiet_s, self.give_up_s, self.max_s = threshold, quiet_s, give_up_s, max_s
        self.spoke_at: float | None = None

    def done(self, t: float, level: float) -> bool:
        if level >= self.threshold:
            self.spoke_at = t
        if t >= self.max_s:
            return True
        if self.spoke_at is None:
            return t >= self.give_up_s
        return t - self.spoke_at >= self.quiet_s
