"""Stream text commands from the OpenAI Responses SSE endpoint."""

import base64
import json
import time
import os
from dataclasses import asdict

import httpx

from ._http import _safe_error_text
from .base import Frame, Message, ProviderError, StreamTiming


def image_part(frame: Frame):
    data = base64.b64encode(frame.jpeg).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/jpeg;base64," + data}


def inputs(messages, images):
    items = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts = [{"type": "input_text", "text": text}] if text else []
        items[-1]["content"] = parts + [image_part(f) for f in images]
    return items


# Kiwi: called with (model, usage, latency_ms, ok) after every planner call.
USAGE_HOOK = None


def _report(model, usage, started, ok):
    if USAGE_HOOK is not None:
        try:
            USAGE_HOOK(model, usage, (time.monotonic() - started) * 1000, ok)
        except Exception:
            pass


class OpenAIResponses:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model="gpt-6-luna", *, api_key=None, base_url="https://api.openai.com/v1"):
        self.model = model
        self.name = f"openai:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def stream(self, messages: list[Message], *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        started = time.monotonic()
        body = {
            "model": self.model,
            "input": inputs(messages, images),
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
            # Kiwi: calls sharing a key are routed to the same prompt cache.
            "prompt_cache_key": "kiwi-planner",
        }
        if tools:
            body["tools"] = [{"type": "function", **asdict(t)} for t in tools]
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("no OpenAI API key (set OPENAI_API_KEY)")
        async with httpx.AsyncClient(timeout=60) as client:
            async with client.stream(
                "POST",
                f"{self.base_url}/responses",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
            ) as response:
                self.timing.mark_headers()
                host = httpx.URL(self.base_url).host
                if not response.is_success:
                    # The body says why (invalid_api_key, model_not_found,
                    # rate_limit_exceeded); keys are scrubbed from it.
                    reason = _safe_error_text(await response.aread(), limit=200)
                    raise ProviderError(f"HTTP {response.status_code} from {host}" + (f": {reason}" if reason else ""))
                saw_event = False
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        self.timing.mark_done()
                        return
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        raise ProviderError(f"{host} sent a reply that is not valid JSON") from None
                    saw_event = True
                    kind = event.get("type") if isinstance(event, dict) else None
                    if kind == "response.output_text.delta":
                        self.timing.mark_token()
                        yield event["delta"]
                    elif kind == "response.completed":
                        self.timing.mark_done()
                        usage = event["response"].get("usage") or {}
                        _report(self.model, usage, started, True)
                        self.timing.input_tokens = usage.get("input_tokens")
                        self.timing.output_tokens = usage.get("output_tokens")
                        return
                    elif kind in (
                        "error",
                        "response.failed",
                        "response.incomplete",
                        "response.refusal.done",
                    ):
                        response_obj = event.get("response") if isinstance(event.get("response"), dict) else {}
                        _report(self.model, response_obj.get("usage"), started, False)
                        raise ProviderError(f"OpenAI Responses: {kind}" + _event_reason(event))
                if not saw_event:
                    kind = response.headers.get("content-type", "").split(";")[0] or "no content type"
                    raise ProviderError(f"{host} sent no stream events (reply type {kind})")
                raise ProviderError("Responses stream ended prematurely")


def _event_reason(event: dict) -> str:
    """ ": <code>: <message>" of an error event, scrubbed, or ""."""
    err = event.get("error")
    if not isinstance(err, dict):
        response = event.get("response")
        err = response.get("error") or response.get("incomplete_details") if isinstance(response, dict) else None
    if not isinstance(err, dict):
        return ""
    text = _safe_error_text(json.dumps({"error": err}).encode(), limit=200)
    return f": {text}" if text else ""


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
