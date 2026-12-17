"""Starts and stops the brain (planner + safety gate) as a child process."""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import sys
import time

from .config import DATA_DIR, Settings


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Brain:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.port = free_port()
        # Proves to the brain that this app started it. Only that app may use
        # Drive (real mouse and keyboard); no other local program gets a session.
        self.token = secrets.token_hex(32)
        self.url = f"ws://127.0.0.1:{self.port}/v1/session"
        self.proc: subprocess.Popen | None = None
        self._log = None

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("FREEFALL_")}
        env.update(
            FREEFALL_OWNER_TOKEN=self.token,
            FREEFALL_EXIT_WITH_APP="1",
            FREEFALL_DATA_DIR=str(DATA_DIR),
            FREEFALL_MAX_SECONDS="300",
            FREEFALL_MAX_TURNS="15",
            PYTHONIOENCODING="utf-8",
        )
        if self.settings.api_key:
            env["OPENAI_API_KEY"] = self.settings.api_key
        return env

    def command(self) -> list[str]:
        exe = sys.executable
        if exe.lower().endswith("pythonw.exe"):
            exe = exe[: -len("pythonw.exe")] + "python.exe"
        return [
            exe, "-c", "import sys; from kiwi import usage; usage.install(); "
            "from freefall.cli import main; sys.exit(main())", "serve",
            "--port", str(self.port),
            "--provider", self.settings.planner,
            "--decider", self.settings.decider,
        ]

    def start(self, timeout: float = 30.0) -> None:
        DATA_DIR.mkdir(exist_ok=True)
        self._log = open(DATA_DIR / "brain.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            self.command(),
            cwd=DATA_DIR,
            env=self.env(),
            stdin=subprocess.PIPE,  # FREEFALL_EXIT_WITH_APP: the brain exits when this closes
            stdout=self._log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.3).close()
                return
            except OSError:
                time.sleep(0.2)
        self.stop()
        raise RuntimeError(f"Kiwi's brain did not start. Details are in {DATA_DIR / 'brain.log'}")

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._log is not None:
            self._log.close()
            self._log = None
