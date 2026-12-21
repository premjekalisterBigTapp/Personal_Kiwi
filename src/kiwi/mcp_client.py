"""MCP connectors: Kiwi as an MCP client, so any MCP server (Gmail, Drive, a database, an internal API)
becomes tools she can use when answering.

Servers are listed in mcp.json next to this project (see mcp.example.json). Tools whose names suggest
they change something (send, delete, create, ...) need the user's approval for each call.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "mcp.json"
CHANGES = re.compile(r"(send|delete|remove|create|update|write|post|move|share|upload|insert|modify|cancel|reply|"
                     r"forward|archive|trash|draft|edit|set|add|put|patch|pay|transfer|book|submit|approve)", re.I)


def tool_name(server: str, tool: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")[:64]


def changes_something(name: str) -> bool:
    return bool(CHANGES.search(name))


class Connectors:
    def __init__(self, confirm: Callable[[str], bool] = lambda summary: False, config: Path = CONFIG):
        self.confirm = confirm
        self.config = config
        self.loop = asyncio.new_event_loop()
        self.sessions: dict[str, object] = {}
        self.tools: dict[str, tuple[str, str, dict, str, list[str]]] = {}  # name -> server, tool, schema, description, roles
        self.errors: dict[str, str] = {}
        self._stop: asyncio.Event | None = None
        self._ready = threading.Event()
        threading.Thread(target=self._run, name="kiwi-mcp", daemon=True).start()

    # ---- lifecycle

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._stop = asyncio.Event()
        self.loop.run_until_complete(self._main())

    async def _main(self) -> None:
        servers = self.servers()
        tasks = [asyncio.create_task(self._serve(name, spec)) for name, spec in servers.items()]
        if not tasks:
            self._ready.set()
        else:
            asyncio.get_running_loop().call_later(20, self._ready.set)  # don't wait forever for a slow server
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def all_servers(self) -> dict:
        """Every server in mcp.json, enabled or not."""
        try:
            data = json.loads(self.config.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            self.errors["mcp.json"] = f"not valid JSON: {exc}"
            return {}
        return {k: v for k, v in (data.get("servers") or {}).items() if isinstance(v, dict)}

    def servers(self) -> dict:
        return {k: v for k, v in self.all_servers().items() if v.get("enabled", True)}

    async def _serve(self, name: str, spec: dict) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=spec["command"], args=spec.get("args", []),
                                       env={**os.environ, **(spec.get("env") or {})}, cwd=spec.get("cwd"))
        roles = spec.get("roles") or ["*"]
        try:
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                for t in listed.tools:
                    schema = t.inputSchema or {"type": "object", "properties": {}}
                    self.tools[tool_name(name, t.name)] = (name, t.name, schema, (t.description or "")[:900], roles)
                self.sessions[name] = session
                self._ready.set()
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # one broken server must not take the others down
            self.errors[name] = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            self.sessions.pop(name, None)
            self.tools = {k: v for k, v in self.tools.items() if v[0] != name}

    def wait_ready(self, timeout: float = 20) -> None:
        self._ready.wait(timeout)

    def close(self) -> None:
        if self._stop is not None:
            self.loop.call_soon_threadsafe(self._stop.set)

    # ---- for the model

    def _for(self, role: str) -> dict:
        return {k: v for k, v in self.tools.items() if "*" in v[4] or role in v[4]}

    def available(self, role: str) -> bool:
        return bool(self._for(role))

    def specs(self, role: str) -> list[dict]:
        return [{"type": "function", "name": k, "description": f"[{srv}] {desc}", "parameters": schema, "strict": False}
                for k, (srv, _tool, schema, desc, _roles) in self._for(role).items()]

    def run(self, name: str, args: dict) -> str:
        if name not in self.tools:
            return f"Unknown tool {name}."
        server, tool, _schema, _desc, _roles = self.tools[name]
        if changes_something(tool):
            summary = f"Use {server} to {tool.replace('_', ' ')}: {json.dumps(args, ensure_ascii=False)[:400]}"
            if not self.confirm(summary):
                return "The user declined this action. Do not try it again; tell the user what you would have done."
        session = self.sessions.get(server)
        if session is None:
            return f"The {server} connector is not running."
        future = asyncio.run_coroutine_threadsafe(session.call_tool(tool, args), self.loop)
        result = future.result(timeout=120)
        parts = []
        for c in result.content:
            text = getattr(c, "text", None)
            parts.append(text if text is not None else f"[{getattr(c, 'type', 'content')}]")
        out = "\n".join(parts) or "(no content)"
        return ("Tool reported an error: " if result.isError else "") + out

    def status(self) -> list[dict]:
        """One row per server in mcp.json: whether it is on, running, its tools, and any error."""
        out = []
        for name, spec in self.all_servers().items():
            names = sorted(v[1] for v in self.tools.values() if v[0] == name)
            out.append({
                "server": name,
                "enabled": bool(spec.get("enabled", True)),
                "running": name in self.sessions,
                "tools": len(names),
                "names": names,
                "error": self.errors.get(name, ""),
                "roles": [str(r) for r in spec.get("roles") or []],
                "note": str(spec.get("_note", ""))[:240],
            })
        if "mcp.json" in self.errors:
            out.append({"server": "mcp.json", "enabled": True, "running": False, "tools": 0, "names": [],
                        "error": self.errors["mcp.json"], "roles": [], "note": ""})
        return out
