"""Kiwi's settings, read from Kiwi/.env (and the real environment, which wins)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
DATA_DIR = ROOT / "data"


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key.strip().removeprefix("export ").strip()] = value
    return out


def value(name: str, default: str) -> str:
    """One setting, read fresh each time so edits to .env apply without a restart.
    Unlike a key, a setting left empty on purpose stays empty."""
    if name in os.environ:
        return os.environ[name]
    return read_env_file(ENV_FILE).get(name, default)


@dataclass(frozen=True)
class Settings:
    api_key: str
    planner: str
    decider: str
    stt_model: str
    stuck_model: str = "gpt-6.3-astra"
    tts_model: str = "gpt-4o-mini-tts"
    tts_voice: str = "coral"


def load(path: Path = ENV_FILE) -> Settings:
    values = read_env_file(path)

    def get(name: str, default: str) -> str:
        return os.environ.get(name) or values.get(name) or default

    return Settings(
        api_key=get("OPENAI_API_KEY", ""),
        planner=get("KIWI_MODEL", "openai:gpt-6.1-terra"),
        decider=get("KIWI_SAFETY_MODEL", "openai:gpt-6-luna"),
        stt_model=get("KIWI_VOICE_MODEL", "gpt-4o-mini-transcribe"),
        stuck_model=get("KIWI_STUCK_MODEL", "gpt-6.3-astra"),
        tts_model=get("KIWI_TTS_MODEL", "gpt-4o-mini-tts"),
        tts_voice=get("KIWI_TTS_VOICE", "coral"),
    )
