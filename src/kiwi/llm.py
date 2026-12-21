"""Text calls to OpenAI for the suite (answers, documents, routing), with usage recorded."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import httpx

from . import config, usage

_client = httpx.Client(timeout=120)
URL = "https://api.openai.com/v1/responses"


class LLMError(RuntimeError):
    pass


def text_of(response: dict) -> str:
    return "".join(
        c.get("text", "") for o in response.get("output", []) for c in (o.get("content") or [])
        if c.get("type") == "output_text"
    )


def call(op: str, model: str, instructions: str, user: str | list, *, schema: dict | None = None,
         tools: list | None = None, effort: str | None = None, max_output_tokens: int = 4000) -> dict:
    """One Responses API call. Returns the raw response."""
    settings = config.load()
    if not settings.api_key:
        raise LLMError(f"No OpenAI key yet. Paste it into {config.ENV_FILE}.")
    body: dict[str, Any] = {
        "model": model, "instructions": instructions, "store": False, "max_output_tokens": max_output_tokens,
        "prompt_cache_key": f"kiwi-{op}",
        "input": user if isinstance(user, list) else [{"role": "user", "content": user}],
    }
    if schema is not None:
        body["text"] = {"format": {"type": "json_schema", "name": "result", "strict": True, "schema": schema}}
    if tools:
        body["tools"] = tools
    if effort:
        body["reasoning"] = {"effort": effort}
    usage.count()
    t0 = time.monotonic()
    try:
        res = _client.post(URL, headers={"Authorization": f"Bearer {settings.api_key}"}, json=body)
        data = res.json() if res.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        usage.record(op, model, None, (time.monotonic() - t0) * 1000, False)
        raise LLMError(f"OpenAI could not be reached: {type(exc).__name__}") from None
    ok = res.status_code == 200 and data.get("status") in (None, "completed")
    usage.record(op, model, data.get("usage"), (time.monotonic() - t0) * 1000, ok)
    if res.status_code != 200:
        message = (data.get("error") or {}).get("message", "")
        raise LLMError(f"OpenAI said HTTP {res.status_code}: {message[:200]}")
    if data.get("status") == "incomplete":
        raise LLMError("The answer was cut off before it finished. Try a narrower request.")
    return data


def structured(op: str, model: str, instructions: str, user: str | list, schema: dict, **kw) -> dict:
    data = call(op, model, instructions, user, schema=schema, **kw)
    try:
        return json.loads(text_of(data))
    except ValueError:
        raise LLMError("The model's reply was not valid JSON.") from None


def with_tools(op: str, model: str, instructions: str, user: str, tools: list,
               run_tool: Callable[[str, dict], str], schema: dict, rounds: int = 4,
               max_output_tokens: int = 4000) -> dict:
    """A structured answer, letting the model call tools first (at most `rounds` times)."""
    conversation: list = [{"role": "user", "content": user}]
    for _ in range(rounds):
        data = call(op, model, instructions, conversation, schema=schema, tools=tools,
                    max_output_tokens=max_output_tokens)
        calls = [o for o in data.get("output", []) if o.get("type") == "function_call"]
        if not calls:
            try:
                return json.loads(text_of(data))
            except ValueError:
                raise LLMError("The model's reply was not valid JSON.") from None
        conversation += data["output"]
        for c in calls:
            try:
                args = json.loads(c.get("arguments") or "{}")
                result = run_tool(c["name"], args)
            except Exception as exc:  # the model hears about it and can try something else
                result = f"Tool failed: {exc}"
            conversation.append({"type": "function_call_output", "call_id": c["call_id"], "output": result[:20000]})
    raise LLMError("Too many tool calls without an answer.")
