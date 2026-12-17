"""Permission before Kiwi shows anything to an AI.

Nothing is sent by default. Before the first use, the owner must allow each kind of content:

  screen     screenshots and the names of controls on screen   (to OpenAI, for screen tasks and stuck mode)
  documents  text from the user's documents and connectors      (to OpenAI, for answers and documents)

Rules:
- The default AI is OpenAI (GPT). Every other provider, Claude included, is off unless the owner
  asks for it in the request itself AND has allowed "claude" in settings.
- Permissions are stored in data/consent.json, can be revoked at any time, and are checked at the
  point of sending, so a revoke takes effect on the next call.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config

KINDS = {
    "screen": "your screen (screenshots and the names of controls on it)",
    "documents": "the text of your documents and connected apps",
    "claude": "Anthropic's Claude models (only ever when you ask for Claude in a request)",
}
DEFAULT_PROVIDER = "openai"


class ConsentRequired(RuntimeError):
    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(f"Kiwi needs your permission to send {KINDS.get(kind, kind)} to an AI. "
                         "Allow it to continue; you can take it back at any time.")


def _path() -> Path:
    return config.DATA_DIR / "consent.json"


def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return {k: bool(v) for k, v in data.items() if k in KINDS}
    except (OSError, ValueError):
        return {}


def granted(kind: str) -> bool:
    return _read().get(kind, False)


def status() -> dict:
    current = _read()
    return {k: {"label": label, "allowed": current.get(k, False)} for k, label in KINDS.items()}


def grant(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown permission {kind}")
    data = _read()
    data[kind] = True
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def revoke(kind: str) -> None:
    data = _read()
    data[kind] = False
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(data, indent=2), encoding="utf-8")


def require(kind: str) -> None:
    """Call right before sending that kind of content. Raises ConsentRequired if not allowed."""
    if not granted(kind):
        raise ConsentRequired(kind)


def require_provider(provider: str, asked_for_by_user: bool) -> None:
    """Refuse any AI other than OpenAI unless the user asked for it in this request and allowed it."""
    name = provider.split(":", 1)[0].strip().lower()
    if name in {"openai", "openai-compatible", ""}:
        return
    if name in {"anthropic", "claude"}:
        if asked_for_by_user and granted("claude"):
            return
        raise ConsentRequired("claude")
    if not asked_for_by_user:
        raise PermissionError(f"Kiwi does not send your data to {provider} unless you ask for it.")
